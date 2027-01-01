# SPDX-License-Identifier: Apache-2.0
"""The desktop app's cluster actions that are not jobs are commands of the command line.

The app shows one command in its confirmation dialog and runs that text on the login node:
it cancels a job, removes the camera previews of a cache, or imports a custom pipeline's
predictions for the viewer. ``tests/fixtures/plan_parity/cluster_actions.json`` holds each
text. The Rust tests hold the app's renderers to it; here ``coperceive experiment cancel``'s
own renderer gives the same cancel command and refuses the same job ids, and the other two
commands, read as a shell reads them, are words the command line's own parser takes, with the
values the app meant. Nothing is run and no scheduler is reached.
"""

from __future__ import annotations

import argparse
import json
import shlex
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from coperceive.cli import build_parser
from coperceive.hpc.scheduler import SchedulerError, SlurmAdapter, cancel_argv

REPO = Path(__file__).resolve().parents[1]
ACTIONS: dict[str, Any] = json.loads(
    (REPO / "tests/fixtures/plan_parity/cluster_actions.json").read_text(encoding="utf-8")
)
PREFIX: list[str] = ACTIONS["profile"]["environment"]["coperceive_command"]


class _Runner:
    """Keeps each command it is given and runs none."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def __call__(self, argv: Sequence[str], *, stdin: str | None = None) -> str:
        self.calls.append(list(argv))
        return ""


@pytest.mark.parametrize(("job_id", "command"), sorted(ACTIONS["cancel"].items()))
def test_the_cancel_command_is_the_apps(job_id: str, command: str) -> None:
    assert shlex.join(cancel_argv(job_id)) == command  # what experiment cancel shows
    runner = _Runner()
    SlurmAdapter(runner).cancel(job_id)
    assert runner.calls == [shlex.split(command)]  # what it runs


@pytest.mark.parametrize("job_id", ACTIONS["refused_job_ids"])
def test_a_job_id_the_app_refuses_is_refused(job_id: str) -> None:
    runner = _Runner()
    with pytest.raises(SchedulerError, match="is not a job id"):
        SlurmAdapter(runner).cancel(job_id)
    assert runner.calls == []


def _parsed(action: dict[str, Any]) -> argparse.Namespace:
    """The action's command as the command line reads it. The app quotes a single quote in
    another way than ``shlex.quote``, so the words are compared, not the text."""
    words = shlex.split(action["command"])
    assert words == action["app_argv"]
    assert words[: len(PREFIX)] == PREFIX
    return build_parser().parse_args(words[len(PREFIX) :])


def test_the_previews_removal_is_dataset_previews_remove() -> None:
    args = _parsed(ACTIONS["previews"])
    assert (args.command, args.dataset_command) == ("dataset", "previews")
    assert args.cache_root == f"{ACTIONS['profile']['results_root']}/coperceive-cache"
    assert args.remove is True


def test_the_predictions_import_is_predictions_import() -> None:
    action = ACTIONS["predictions_import"]
    args = _parsed(action)
    assert (args.command, args.predictions_command) == ("predictions", "import")
    assert args.file == f"{action['output_dir']}/predictions.jsonl"
    assert args.run == action["plan_id"]
    assert args.root == action["scenes_root"]
    assert args.predictions == action["predictions_root"]
    assert args.scene == action["scene"]
    # An earlier import of the run is replaced, which the dialog says.
    assert args.force is True
