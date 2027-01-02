# SPDX-License-Identifier: Apache-2.0
# pyright: reportPrivateUsage=false
"""``coperceive --version`` and ``coperceive.__version__`` are the package metadata's
version (one source: ``[project] version`` in pyproject.toml, coperceive/_version.py)."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable
from importlib import metadata
from pathlib import Path

import coperceive
import pytest
from coperceive import _version, cli


def test_the_version_is_the_package_metadata() -> None:
    assert coperceive.__version__ == metadata.version("coperceive")


def test_coperceive_dash_dash_version_prints_the_package_metadata() -> None:
    done = subprocess.run(
        [sys.executable, "-m", "coperceive", "--version"],
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )
    assert done.stdout.strip() == f"coperceive {metadata.version('coperceive')}"


def test_an_uninstalled_checkout_reads_its_pyproject(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def missing(_name: str) -> str:
        raise metadata.PackageNotFoundError("coperceive")

    monkeypatch.setattr(_version, "dist_info", lambda: None)
    monkeypatch.setattr(metadata, "version", missing)
    # This checkout's pyproject.toml, the file a release bumps.
    root = Path(_version.__file__).resolve().parent.parent
    expected = _version._from_pyproject(root)  # pyright: ignore[reportPrivateUsage]
    assert expected is not None and expected != _version.UNKNOWN
    assert _version.version() == expected
    # Another project's pyproject.toml, or none, is not taken for coperceive's.
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "other"\nversion = "9.9.9"\n', encoding="utf-8"
    )
    assert _version._from_pyproject(tmp_path) is None  # pyright: ignore[reportPrivateUsage]
    assert _version._from_pyproject(tmp_path / "none") is None  # pyright: ignore[reportPrivateUsage]


def _install(folder: Path, name: str, version: str, direct_url: str | None = None) -> None:
    info = folder / name
    info.mkdir(parents=True)
    header = f"Metadata-Version: 2.4\nName: coperceive\nVersion: {version}\n"
    (info / "METADATA").write_text(f"{header}\nVersion: 7.7.7 é\n", encoding="utf-8")
    if direct_url is not None:
        (info / "direct_url.json").write_text(direct_url, encoding="utf-8")


def test_the_version_is_read_from_the_folder_importlib_metadata_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first installed copy on the path, past missing folders and the plugins' own ones."""
    url = '{"url": "file:///data/coperceive", "dir_info": {"editable": true}}'
    _install(tmp_path / "first", "coperceive_griffin_model-9.0.dist-info", "9.0")
    _install(tmp_path / "second", "coperceive-1.2.3rc1.dist-info", "1.2.3rc1", url)
    _install(tmp_path / "third", "coperceive-4.0.dist-info", "4.0")
    path = [str(tmp_path / name) for name in ("none", "first", "second", "third")]
    monkeypatch.setattr(sys, "path", [*path, *sys.path])
    assert _version.dist_info() == str(tmp_path / "second" / "coperceive-1.2.3rc1.dist-info")
    assert _version.version() == metadata.version("coperceive") == "1.2.3rc1"
    assert cli._install_facts(tmp_path)["editable"] is True
    monkeypatch.setattr(sys, "path", [str(tmp_path / "third"), *sys.path])
    assert cli._install_facts(tmp_path)["editable"] is False


@pytest.mark.parametrize("other", ["coperceive-1.0.dist-info", "coperceive.egg-info"])
def test_an_unclear_install_is_left_to_importlib_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, other: str
) -> None:
    _install(tmp_path, other, "1.0")
    _install(tmp_path, "coperceive-2.0.dist-info", "2.0")
    monkeypatch.setattr(sys, "path", [str(tmp_path), *sys.path])
    assert _version.dist_info() is None
    assert _version.version() == metadata.version("coperceive")


_SHA = "0123456789abcdef0123456789abcdef01234567"
_OTHER_SHA = "89abcdef0123456789abcdef0123456789abcdef"


def _git_dir(checkout: Path, head: str) -> Path:
    git_dir = checkout / ".git"
    git_dir.mkdir(parents=True)
    (git_dir / "HEAD").write_text(head + "\n", encoding="utf-8")
    return git_dir


def test_git_head_reads_a_branch_from_a_loose_ref(tmp_path: Path) -> None:
    git_dir = _git_dir(tmp_path, "ref: refs/heads/release/v0.1.1")
    (git_dir / "refs" / "heads" / "release").mkdir(parents=True)
    (git_dir / "refs" / "heads" / "release" / "v0.1.1").write_text(_SHA + "\n", encoding="utf-8")
    assert cli._git_head(tmp_path) == {"commit": _SHA, "ref": "release/v0.1.1"}


def test_git_head_reads_packed_refs_and_a_detached_head(tmp_path: Path) -> None:
    git_dir = _git_dir(tmp_path / "packed", "ref: refs/heads/main")
    (git_dir / "packed-refs").write_text(
        "# pack-refs with: peeled fully-peeled sorted\n"
        f"{_OTHER_SHA} refs/heads/other\n"
        f"{_SHA} refs/heads/main\n"
        f"^{_OTHER_SHA}\n",
        encoding="utf-8",
    )
    assert cli._git_head(tmp_path / "packed") == {"commit": _SHA, "ref": "main"}
    _git_dir(tmp_path / "detached", _SHA)
    assert cli._git_head(tmp_path / "detached") == {"commit": _SHA, "ref": "HEAD"}
    _git_dir(tmp_path / "unborn", "ref: refs/heads/main")
    assert cli._git_head(tmp_path / "unborn") == {"commit": None, "ref": "main"}


def test_git_head_follows_a_worktree_git_file_to_its_common_dir(tmp_path: Path) -> None:
    main_git = _git_dir(tmp_path / "main", "ref: refs/heads/main")
    (main_git / "refs" / "heads").mkdir(parents=True)
    (main_git / "refs" / "heads" / "feature").write_text(_SHA + "\n", encoding="utf-8")
    worktree_git = main_git / "worktrees" / "wt"
    worktree_git.mkdir(parents=True)
    (worktree_git / "HEAD").write_text("ref: refs/heads/feature\n", encoding="utf-8")
    (worktree_git / "commondir").write_text("../..\n", encoding="utf-8")
    (tmp_path / "wt").mkdir()
    (tmp_path / "wt" / ".git").write_text("gitdir: ../main/.git/worktrees/wt\n", encoding="utf-8")
    assert cli._git_head(tmp_path / "wt") == {"commit": _SHA, "ref": "feature"}


def test_git_head_is_none_outside_a_checkout(tmp_path: Path) -> None:
    assert cli._git_head(tmp_path) is None
    (tmp_path / ".git").write_text("not a pointer\n", encoding="utf-8")
    assert cli._git_head(tmp_path) is None


class _Distribution:
    def __init__(self, direct_url: str | None) -> None:
        self._direct_url = direct_url

    def read_text(self, filename: str) -> str | None:
        return self._direct_url if filename == "direct_url.json" else None


@pytest.mark.parametrize(
    ("direct_url", "editable"),
    [
        ('{"url": "file:///data/coperceive", "dir_info": {"editable": true}}', True),
        (
            '{"url": "https://example.org/coperceive.git", '
            '"vcs_info": {"vcs": "git", "commit_id": "abc", "requested_revision": "v0.1.3"}}',
            False,
        ),
        (None, False),
    ],
)
def test_install_facts_read_pep_610_direct_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, direct_url: str | None, editable: bool
) -> None:
    import json

    def distribution(_name: str) -> _Distribution:
        return _Distribution(direct_url)

    monkeypatch.setattr(_version, "dist_info", lambda: None)
    monkeypatch.setattr(metadata, "distribution", distribution)
    _git_dir(tmp_path, _SHA)
    facts = cli._install_facts(tmp_path)
    assert facts["location"] == str(tmp_path)
    assert facts["editable"] is editable
    assert facts["git"] == {"commit": _SHA, "ref": "HEAD"}
    if direct_url is None:
        assert facts["direct_url"] is None
    else:
        stored = facts["direct_url"]
        assert isinstance(stored, str) and "\n" not in stored and ": " not in stored
        assert json.loads(stored) == json.loads(direct_url)


def test_install_facts_without_a_distribution_are_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def missing(_name: str) -> object:
        raise metadata.PackageNotFoundError("coperceive")

    monkeypatch.setattr(_version, "dist_info", lambda: None)
    monkeypatch.setattr(metadata, "distribution", missing)
    assert cli._install_facts(tmp_path) == {
        "location": str(tmp_path),
        "editable": None,
        "git": None,
        "direct_url": None,
    }


def test_capabilities_reports_where_this_copy_is_installed(
    capsys: pytest.CaptureFixture[str],
) -> None:
    import json

    cli.main(["capabilities"])
    install = json.loads(capsys.readouterr().out)["install"]
    assert set(install) == {"location", "editable", "git", "direct_url"}
    # The same directory as the app's older-build probe prints (abspath, not realpath).
    package = os.path.dirname(os.path.abspath(coperceive.__file__))
    assert install["location"] == os.path.dirname(package)


# The folder is reported as its own bytes decoded as UTF-8, as the app reads it and as
# `coperceive cluster update` reads its own folder, whatever the locale: on a cluster whose
# locale is ISO-8859-1, Python names the UTF-8 folder "home ü" as "home Ã¼".


def _latin1_fsencode(value: str | bytes) -> bytes:
    """``os.fsencode`` as it is under an ISO-8859-1 locale."""
    return value if isinstance(value, bytes) else value.encode("latin-1", "surrogateescape")


def _utf8_fsencode(value: str | bytes) -> bytes:
    """``os.fsencode`` as it is under a UTF-8 locale."""
    return value if isinstance(value, bytes) else value.encode("utf-8", "surrogateescape")


def _capabilities_printed(monkeypatch: pytest.MonkeyPatch, location: str) -> str:
    """The ``capabilities`` line of a copy whose package folder Python names ``location``."""
    import contextlib
    import io

    def missing(_name: str) -> object:
        raise metadata.PackageNotFoundError("coperceive")

    monkeypatch.setattr(_version, "dist_info", lambda: None)
    monkeypatch.setattr(metadata, "distribution", missing)
    monkeypatch.setattr(cli, "_package_location", lambda: Path(location))
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        cli.main(["capabilities"])
    return out.getvalue()


def test_capabilities_reports_a_utf8_folder_by_its_bytes_under_a_latin1_locale(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json

    from coperceive.cluster_update import os_text

    folder = "/home/u/home ü/coperceive"
    named = folder.encode("utf-8").decode("latin-1")
    assert named == "/home/u/home Ã¼/coperceive"
    monkeypatch.setattr(os, "fsencode", _latin1_fsencode)
    printed = _capabilities_printed(monkeypatch, named)
    assert printed.isascii()
    assert '"location": "/home/u/home \\u00fc/coperceive"' in printed
    location = json.loads(printed)["install"]["location"]
    assert location == folder
    # The rule `cluster update` reads its checkout folder by, so both name one folder.
    assert location == os_text(named, "The checkout folder", "Rename it.")


@pytest.mark.parametrize(
    ("fsencode", "named"),
    [
        # Byte 0xfc after "caf": Python names it with a surrogate escape under UTF-8 ...
        (_utf8_fsencode, "/home/u/caf\udcfc"),
        # ... and as the letter ü under ISO-8859-1.
        (_latin1_fsencode, "/home/u/caf\u00fc"),
    ],
    ids=["utf-8", "iso-8859-1"],
)
def test_capabilities_marks_a_byte_that_is_not_utf8_so_the_app_can_read_it(
    monkeypatch: pytest.MonkeyPatch, fsencode: Callable[[str | bytes], bytes], named: str
) -> None:
    import json

    monkeypatch.setattr(os, "fsencode", fsencode)
    printed = _capabilities_printed(monkeypatch, named)
    # No lone surrogate escape: the app's JSON reader refuses the whole document for one.
    assert "\\ud" not in printed
    assert json.loads(printed)["install"]["location"] == "/home/u/caf\ufffd"
