# SPDX-License-Identifier: Apache-2.0
"""The command the desktop app runs on the cluster to build a built-in run's capsule.

``tests/fixtures/capsule_command/cases.json`` holds, for each case, the argv and the quoted
SSH line the app builds (``src-tauri/src/repro.rs`` checks it builds exactly these). Here the
command line has to read each argv as the capsule export it means, and a POSIX shell has to
split each line back into the argv, so the app's command and the CLI cannot drift apart.
"""

from __future__ import annotations

import json
import shlex
from pathlib import Path
from typing import Any

import pytest
from coperceive.cli import build_parser

FIXTURE = Path(__file__).parent / "fixtures" / "capsule_command" / "cases.json"
CASES = json.loads(FIXTURE.read_text(encoding="utf-8"))["cases"]


@pytest.mark.parametrize("case", CASES, ids=[case["name"] for case in CASES])
def test_the_app_command_is_a_capsule_export_the_cli_accepts(case: dict[str, Any]) -> None:
    expect = case["expect"]
    argv: list[str] = expect["argv"]
    prefix: list[str] = case["coperceive_command"]
    assert argv[: len(prefix)] == prefix
    args = build_parser("repro").parse_args(argv[len(prefix) :])
    assert args.repro_command == "export"
    assert args.run_id == case["plan_id"]
    assert args.capsule is True
    assert args.allow_no_job_spec is True
    assert args.stdout is True
    assert args.out is None and args.profile is None
    assert args.root == expect["scenes"]
    assert args.predictions == case["output_dir"]
    assert args.checkpoint == expect["checkpoint"]
    assert args.time_limit == expect["time_limit"]
    assert args.gpus is None and args.memory is None and args.job_spec is None


@pytest.mark.parametrize("case", CASES, ids=[case["name"] for case in CASES])
def test_a_shell_splits_the_app_line_back_into_the_argv(case: dict[str, Any]) -> None:
    assert shlex.split(case["expect"]["line"]) == case["expect"]["argv"]


def test_the_cases_cover_awkward_paths_and_a_dropped_time_limit() -> None:
    lines = " ".join(case["expect"]["line"] for case in CASES)
    for awkward in (" ", "'", "$", "`", "\u00e8"):
        assert awkward in lines
    assert [case["expect"]["time_limit"] for case in CASES] == ["01:00:00", None, "1-12:00:00"]
