# SPDX-License-Identifier: Apache-2.0
"""Which coperceive code this program is, and which one made a run.

A run made from a git checkout of coperceive records the commit that is checked out and
whether the tree had changes that are not in it. A package that pip built from a git address
records that commit in its installed metadata (PEP 610). Any other installed package, and a
copy without ``.git``, has its version only: the commit is then ``None``, never a guess. It is
never the commit of another repository that holds the environment or a copy of the package.

Asking git has a time limit and never raises: without an answer the value is ``None``.
Nothing that compares runs or cached scenes reads these values (docs/spec/model-plugin.md,
§Provenance).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import cast

from coperceive._version import DISTRIBUTION, version

#: The keys of ``run.json``'s provenance, and of ``run.code`` in a capsule.
COMMIT_KEY = "coperceive_commit"
CHANGED_KEY = "coperceive_changed"
#: What ``coperceive model train`` writes into the run folder: the code that trained.
TRAINING_CODE_FILE = "coperceive-code.json"
TRAINING_CODE_FORMAT = "coperceive-training-code"
#: The folders of a checkout whose code a run executes.
CODE_FOLDERS = ("coperceive", "plugins")
_COMMIT_TIMEOUT_S = 2.0
_CHANGES_TIMEOUT_S = 5.0
_HEX40 = re.compile(r"[0-9a-f]{40}")
# What ``git rev-parse --show-cdup HEAD`` prints in the top folder of a repository: an empty way
# up to that folder, then the commit. In a folder below it the first line holds "../".
_TOP_AND_COMMIT = re.compile(r"\n([0-9a-f]{40})\n")
# Variables that make git answer for another repository than the folder it is asked about (a
# git hook sets some of them for every program it starts).
_GIT_PLACES = (
    *("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY"),
    *("GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_NAMESPACE", "GIT_PREFIX"),
)


@dataclass(frozen=True)
class CodeState:
    """``commit`` is ``None`` when it is not known. ``changed`` says whether the code had
    changes that are not in that commit; ``None`` when that is not known."""

    commit: str | None = None
    changed: bool | None = None

    def provenance(self) -> dict[str, object]:
        """The two keys of ``run.json``, always both: ``null`` says "not known"."""
        return {COMMIT_KEY: self.commit, CHANGED_KEY: self.changed}

    def run_code(self) -> dict[str, object]:
        """The keys of a capsule's ``run.code``: ``coperceive_changed`` only when known."""
        known = self.commit is not None and self.changed is not None
        return {COMMIT_KEY: self.commit, **({CHANGED_KEY: self.changed} if known else {})}

    def unknown(self) -> list[str]:
        """What a capsule lists under ``unknown``."""
        if self.commit is None:
            return [f"run.code.{COMMIT_KEY}"]
        return [f"run.code.{CHANGED_KEY}"] if self.changed is None else []


def head_commit(root: Path) -> str | None:
    """The commit checked out at ``root``, when that folder is a git checkout; else ``None``.
    Git says itself that ``root`` is the top folder of the repository it answers for: below an
    unusable ``.git`` it can find the repository of a folder above."""
    root = root.resolve()
    if not (root / ".git").exists():
        return None
    answer = _git(root, "rev-parse", "--show-cdup", "HEAD", timeout=_COMMIT_TIMEOUT_S)
    found = _TOP_AND_COMMIT.fullmatch(answer or "")
    return None if found is None else found.group(1)


def uncommitted_changes(root: Path) -> bool | None:
    """Whether a file under ``CODE_FOLDERS`` of the checkout at ``root`` differs from its
    commit or is not in it; files git ignores do not count. ``None`` when git gave no answer
    in time. Only those folders are read, which keeps this short on a shared file system."""
    options = ("status", "--porcelain", "--untracked-files=all", "--")
    listed = _git(root, *options, *CODE_FOLDERS, timeout=_CHANGES_TIMEOUT_S)
    return None if listed is None else bool(listed.strip())


def tree_code(root: Path) -> CodeState:
    """The code of the coperceive tree at ``root``. Nothing is known of a folder that is not
    coperceive's own checkout: another project may hold a copy of the package."""
    root = root.resolve()
    commit = head_commit(root) if _is_own_tree(root) else None
    return CodeState(commit, None if commit is None else uncommitted_changes(root))


@lru_cache(maxsize=1)
def running_code() -> CodeState:
    """The code this program was imported from, asked once, at the first run of the process:
    a checkout that is updated later does not change the code that is already loaded. A plugin
    is loaded again by each run, so when a checkout is updated while a sweep runs, the plugin
    code of the later cells can be newer than what this says."""
    package = Path(__file__).resolve().parent
    tree = tree_code(package.parent)
    return tree if tree.commit is not None else CodeState(_installed_commit(package))


def recorded_code(record: Mapping[str, object] | None) -> CodeState:
    """What a run's provenance (or the file of a training) says; nothing for a run of a
    coperceive that did not record it, or for a value of another form."""
    commit = None if record is None else record.get(COMMIT_KEY)
    if record is None or not isinstance(commit, str) or not _HEX40.fullmatch(commit):
        return CodeState()
    changed = record.get(CHANGED_KEY)
    return CodeState(commit, changed if isinstance(changed, bool) else None)


def joined_code(now: CodeState, earlier: CodeState) -> CodeState:
    """One statement for a run folder that two commands filled: the commit only when both
    were at the same one, and changes when either had some."""
    if now.commit is None or now.commit != earlier.commit:
        return CodeState()
    both = (now.changed, earlier.changed)
    return CodeState(now.commit, True if True in both else None if None in both else False)


def code_of_training(run_dir: Path, *, continued: bool, resume_from: Path | None) -> CodeState:
    """The code of a training that starts now, joined with the code of all it goes on from:
    the checkpoints and curve points the run folder holds (``continued``), and the folder of
    the checkpoint it resumes from, which can be another run's. A link counts as the file it
    leads to, so a checkpoint kept where no statement lies has no known code."""
    folders = [run_dir] if continued else []
    if resume_from is not None:
        folders.append(resume_from.resolve().parent)
    code = running_code()
    for folder in folders:
        code = joined_code(code, training_code(folder))
    return code


def training_statement(code: CodeState) -> bytes:
    """The content of ``TRAINING_CODE_FILE``."""
    document = {
        "format": TRAINING_CODE_FORMAT,
        "format_version": 1,
        "coperceive_version": version(),
        **code.provenance(),
    }
    return (json.dumps(document, indent=2) + "\n").encode("utf-8")


def stored_statement(run_dir: Path) -> bytes | None:
    """The file as it is now, to be put back; ``None`` when there is none."""
    try:
        return (run_dir / TRAINING_CODE_FILE).read_bytes()
    except OSError:
        return None


def put_statement(run_dir: Path, statement: bytes | None) -> None:
    """Make ``statement`` the run folder's file; ``None`` leaves the folder without one. A
    file that cannot be written is said once and never stops the training."""
    path = run_dir / TRAINING_CODE_FILE
    try:
        path.unlink(missing_ok=True)  # an old statement must not outlive a failed write
        if statement is not None:
            path.write_bytes(statement)
    except OSError as exc:
        print(
            f"{path} could not be written ({exc}), so the run does not say which coperceive "
            "commit trained it. The training itself is not affected.",
            file=sys.stderr,
            flush=True,
        )


def training_code(run_dir: Path) -> CodeState:
    """What the run folder's file says; nothing when it is absent or unreadable."""
    try:
        record: object = json.loads((run_dir / TRAINING_CODE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return CodeState()
    return recorded_code(cast(dict[str, object], record) if isinstance(record, dict) else None)


def rerun_notes(recorded: CodeState, bound: CodeState) -> tuple[str, ...]:
    """What ``repro rerun`` says about the code of the capsule's run beside the coperceive
    tree the new job runs. Nothing for a run that does not record its commit."""
    if recorded.commit is None:
        return ()
    made = f"the capsule's run was made by coperceive at commit {recorded.commit}"
    notes: list[str] = []
    if bound.commit is None:
        notes.append(
            f"{made}; the commit of the coperceive tree bound here is not known, so it cannot "
            "be said whether the rerun uses the same code. Bind a git checkout of coperceive "
            "at that commit to be sure"
        )
    elif bound.commit != recorded.commit:
        notes.append(
            f"{made}, and the coperceive tree bound here is at commit {bound.commit}, so the "
            "rerun can give other results. Bind a checkout at the run's commit to use the same "
            "code"
        )
    if recorded.changed:
        notes.append(
            "the coperceive code of the capsule's run had changes that are not in its commit, "
            "so no checkout is known to hold the same code"
        )
    if bound.changed:
        notes.append(
            "the coperceive tree bound here has changes that are not in its commit, and the "
            "rerun uses them. Commit or remove them to rerun from the commit alone"
        )
    return tuple(notes)


def _git(root: Path, *arguments: str, timeout: float) -> str | None:
    """What git prints for the repository whose folder is ``root``; ``None`` when git is
    missing, refuses or needs longer. It takes no lock and does not start the file monitor
    the checkout's config may name (``core.fsmonitor``). ``git status`` can still start a
    content filter (``filter.<name>.clean`` or ``.process``) that the config and the attributes
    of the checkout name, for a tracked file whose size or times changed; that is inside the
    time limit and git's own refusal of a repository of another account. Every caller asks
    about a tree whose Python code is run or is about to be."""
    env = {name: value for name, value in os.environ.items() if name not in _GIT_PLACES}
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0")
    env["GIT_CEILING_DIRECTORIES"] = str(root.parent)
    try:
        done = subprocess.run(
            ["git", "-C", str(root), "-c", "core.fsmonitor=false", *arguments],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=timeout,
            check=False,
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def _is_own_tree(root: Path) -> bool:
    import tomllib

    try:
        with (root / "pyproject.toml").open("rb") as handle:
            project: object = tomllib.load(handle).get("project")
    except (OSError, ValueError):
        return False
    if not isinstance(project, dict):
        return False
    return cast(dict[str, object], project).get("name") == DISTRIBUTION


def _installed_commit(package: Path) -> str | None:
    """The commit pip built the installed package from, when it was a git address and
    ``package`` is that installation: a tree on ``PYTHONPATH`` can hide an installed one."""
    from importlib import metadata  # loaded here: it costs seconds on a network file system

    try:
        installed = metadata.distribution(DISTRIBUTION)
        file = Path(str(installed.locate_file("coperceive/code_state.py"))).resolve()
        if file.parent != package or not file.is_file():
            return None
        loaded: object = json.loads(installed.read_text("direct_url.json") or "null")
    except (metadata.PackageNotFoundError, OSError, ValueError):
        return None
    source = cast(dict[str, object], loaded).get("vcs_info") if isinstance(loaded, dict) else None
    if not isinstance(source, dict):
        return None
    info = cast(dict[str, object], source)
    commit = info.get("commit_id")
    if info.get("vcs") != "git" or not isinstance(commit, str) or not _HEX40.fullmatch(commit):
        return None
    return commit


__all__ = [
    "CHANGED_KEY",
    "COMMIT_KEY",
    "TRAINING_CODE_FILE",
    "CodeState",
    "code_of_training",
    "head_commit",
    "joined_code",
    "put_statement",
    "recorded_code",
    "rerun_notes",
    "running_code",
    "stored_statement",
    "training_code",
    "training_statement",
    "tree_code",
    "uncommitted_changes",
]
