# SPDX-License-Identifier: Apache-2.0
"""The state of each task of a job array, read by the command line as the desktop app reads it.

``tests/fixtures/slurm_array_task_states.json`` holds scheduler lines and the state of each
task they give. ``parse_array_task_states`` (``coperceive robustness status``) is held to them
here; the app's job watcher (``parse_array_task_states`` in ``src-tauri/src/job_watch.rs``) is
held to the same file by its Rust test, so the two cannot read a task differently.
"""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path
from typing import Any

import pytest
from coperceive.hpc import SlurmAdapter, parse_array_task_states

REPO = Path(__file__).resolve().parents[1]
VECTORS: dict[str, Any] = json.loads(
    (REPO / "tests" / "fixtures" / "slurm_array_task_states.json").read_text(encoding="utf-8")
)


def _names() -> list[str]:
    return [vector["name"] for vector in VECTORS["vectors"]]


@pytest.mark.parametrize("name", _names())
def test_each_vector_gives_the_states_it_lists(name: str) -> None:
    (vector,) = [item for item in VECTORS["vectors"] if item["name"] == name]
    found = parse_array_task_states(vector["text"], vector["job_id"], vector["tasks"])
    printed = {str(index): [state.value, word] for index, (state, word) in found.items()}
    assert printed == vector["states"], name


def test_the_app_reads_the_same_vector_file() -> None:
    """The Rust test names this file; a moved or renamed file would leave it holding nothing."""
    source = (REPO / "src-tauri" / "src" / "job_watch.rs").read_text(encoding="utf-8")
    assert '"/../tests/fixtures/slurm_array_task_states.json"' in source
    assert "fn array_task_lines_are_read_as_the_command_line_reads_them" in source
    assert len(VECTORS["vectors"]) >= 8


def _app_questions() -> list[str]:
    """The two commands the app's ``watch_array_tasks`` runs, as written in its source."""
    source = (REPO / "src-tauri" / "src" / "job_watch.rs").read_text(encoding="utf-8")
    body = source.split("pub fn watch_array_tasks(", 1)[1].split("\n}\n", 1)[0]
    return re.findall(r'format!\("((?:sacct|squeue) [^"]*)"\)', body)


def test_the_app_asks_the_command_lines_two_questions() -> None:
    """The app's two read-only commands are the command line's argv, joined, with only the
    job name and user added to the output fields (to check whose job each line is) and the
    error stream dropped. A flag changed on one side alone fails here."""
    asked: list[list[str]] = []

    def runner(argv: list[str]) -> str:
        asked.append(list(argv))
        return ""

    SlurmAdapter(runner).array_task_states("4242", 2)
    expected: list[str] = []
    for argv, added in zip(asked, (",JobName,User", "|%.256j|%u"), strict=True):
        joined = shlex.join([*argv[:-1], argv[-1] + added]).replace("4242", "{job_id}")
        expected.append(f"{joined} 2>/dev/null")
    assert [argv[0] for argv in asked] == ["sacct", "squeue"]
    assert _app_questions() == expected
