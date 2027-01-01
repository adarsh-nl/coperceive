# SPDX-License-Identifier: Apache-2.0
"""``coperceive experiment plan|submit|status|cancel|fetch``: one experiment as one Slurm run.

An experiment is the ``experiment`` block of the capsule format (repro card version 2).
It holds no path: the paths come from ``--bind NAME=PATH``, under the binding names of
the job spec. ``plan`` turns the experiment and the bindings into the command line that
``coperceive model run --slurm`` would take and hands it to that command's own parser and
planner, so both write the same job script and job spec; it submits nothing. ``submit``
plans the same way and calls ``sbatch`` only after a confirmation, and always for a run
id that has not run. ``status`` asks Slurm through the Slurm adapter of
``coperceive.hpc``; ``cancel`` asks Slurm to cancel a run's pending or running job after the
same kind of confirmation; ``fetch`` copies a finished run's small files and writes its run
record (the ``run`` block of a capsule) beside them, and does the same for every finished cell
of a grid (``coperceive.models.experiment_fetch``).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import shlex
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import cast

from coperceive.code_state import recorded_code
from coperceive.errors import CoperceiveError
from coperceive.evaluation.presets import PresetError, get_preset
from coperceive.evaluation.scoring import config_sha256, resolve_scoring
from coperceive.hpc.scheduler import JobState, SchedulerError, SlurmAdapter, cancel_argv
from coperceive.models import overrides as config_overrides
from coperceive.models.batch import RunOptions, utc_now
from coperceive.models.commands import (
    PlannedJob,
    config_diff,
    plan_slurm,
    prepare_run,
    print_planned,
    run_arguments,
)
from coperceive.models.package import provenance_note
from coperceive.models.slurm import (
    ARRAY_LIMIT_MAX,
    SLURM_DIR,
    job_spec_path,
    submit,
    validate_run_id,
)
from coperceive.models.spec import (
    CONFIG_OVERRIDES,
    Manifest,
    check_options,
    manifest_sha256,
    select_model,
)
from coperceive.repro.capsule import array_run_id, experiment_id, scene_ids_sha256
from coperceive.repro.experiment import Experiment, RunRecord
from coperceive.repro.schema import ReproError, fits, validate_card, validate_experiment
from coperceive.robustness.spec import PerturbationSpec
from coperceive.viewdata import scene_directories

SUBMISSION_FORMAT = "coperceive-experiment-submission"
SUBMISSION_VERSION = 1
SUBMISSION_SUFFIX = ".submission.json"
# The submission record's kind of a training (experiment train); a model run's has no kind.
TRAIN_KIND = "train"
# What plan and submit say about an experiment with a train block; the app's evaluation
# planner says the same (tests/fixtures/plan_parity/train_cases.json, its refusals).
TRAINING_REFUSED = (
    "The experiment trains a model (it has a train block), and an evaluation plan cannot run "
    "a training. Plan it with 'coperceive experiment train'."
)
RUN_RECORD_FILE = "run-record.json"
EXPERIMENT_FILE = "experiment.json"
JOB_SPEC_FILE = "job.json"
# What fetch copies: the run's own small files. Scene data (points, images) is never in a
# run folder, and a file of another kind or above the size limit is listed, not copied.
FETCH_SUFFIXES = frozenset({".json", ".jsonl", ".parquet", ".log", ".txt", ".csv"})
FETCH_MAX_BYTES = 256 * 1024 * 1024
_EXPERIMENT_MAX_BYTES = 1024 * 1024
_SCHEDULER_TIMEOUT_S = 60
# The most cells a grid may have unless --max-cells says otherwise (as a robustness sweep).
GRID_MAX_CELLS = 64
_ENDED = (JobState.COMPLETED, JobState.FAILED, JobState.CANCELLED)
# What ``confirmed`` asks before a submission, and what it says without a terminal.
_SUBMIT_QUESTION = "The job is submitted with: {command}\nSubmit it? [y/N] "
_SUBMIT_NO_TERMINAL = (
    "Nothing was submitted. This command asks before it submits and this is not a "
    "terminal: read the job script above, then run the command again with --yes."
)
_TIMINGS = ("staging_s", "conversion_s", "inference_s", "per_sample_s", "wall_s")
# The job spec's binding names, and the model run flag each one stands for.
_PATH_FLAGS = {
    "manifest": "--manifest",
    "scenes": "--scenes",
    "out": "--out",
    "raw": "--raw-root",
    "artifacts": "--artifacts",
    "eval_config": "--eval-config",
    "plugin_python": "--plugin-python",
    "python": "--slurm-python",
    "logs": "--slurm-logs",
    "results": "--slurm-results",
}
_MEDIA = re.compile(r"media-([1-9][0-9]{0,2})")
_JOB_ID = re.compile(r"[0-9]{1,18}")
_OPTION = re.compile(r"option-([^=]+)")
# The path options that come first on the run line, in this order; the others follow by name.
_PATH_OPTION_ORDER = {"checkpoint": 0, "ckpt_root": 1}
_SLURM_FLAGS = (
    ("slurm_partition", "--slurm-partition"),
    ("slurm_gres", "--slurm-gres"),
    ("slurm_constraint", "--slurm-constraint"),
    ("slurm_scratch_template", "--slurm-scratch-template"),
)


class ExperimentError(CoperceiveError):
    """A user error of ``coperceive experiment`` (exit 1). The message says what to do."""


def add_parser(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:  # type: ignore[type-arg]
    experiment = sub.add_parser(
        "experiment",
        help="Plan, submit, follow and fetch one Slurm run of an experiment file.",
        description=(
            "An experiment file is the experiment block of a reproducibility capsule (repro "
            "card version 2): dataset, scenes, model, checkpoint, evaluation and faults, with "
            "no paths. These commands run it as 'coperceive model run --slurm --evaluate' "
            "would, with the paths given as --bind NAME=PATH. An experiment with a train "
            "block is planned by 'train', as 'coperceive model train --slurm' would plan it."
        ),
    )
    commands = experiment.add_subparsers(dest="experiment_command", required=True)
    plan = commands.add_parser(
        "plan",
        help="Write and print the job script of an experiment; submit nothing.",
        description=(
            "Checks the experiment file and the bound paths, has the model's plugin check "
            "the experiment's config overrides against the checkpoint's own config and "
            "prints the diff, prints the equivalent 'model run' command line, then writes "
            "and prints exactly the job script and job spec that command writes. Nothing is "
            "submitted."
        ),
    )
    _plan_arguments(plan)
    plan.set_defaults(func=plan_command)
    submit_parser = commands.add_parser(
        "submit",
        help="Plan an experiment as 'plan' does, then submit it after a confirmation.",
        description=(
            "Plans the experiment as 'experiment plan' does, shows the sbatch command, and "
            "submits only after a yes: a question on a terminal (the answer defaults to no), "
            "--yes elsewhere. It always starts a new run: a run id that was submitted or "
            "has a run folder under the out binding is refused, and --force is never added. "
            "Writes <out>/.slurm/<run_id>.submission.json, which status, cancel and fetch "
            "read."
        ),
    )
    _plan_arguments(submit_parser)
    submit_parser.add_argument(
        "--yes",
        action="store_true",
        help=(
            "Submit without asking, for scripts and other places without a terminal. Read "
            "the plan first: the job runs as printed."
        ),
    )
    submit_parser.set_defaults(func=submit_command)
    status = commands.add_parser(
        "status",
        help="The scheduler state of a submitted run's job.",
        description=(
            "Prints pending, running, completed, failed, cancelled or unknown, with "
            "Slurm's own word for it. Asks squeue, then Slurm's accounting (sacct) once the "
            "job has left the queue; a job neither knows is unknown, never guessed."
        ),
    )
    _run_arguments(status)
    status.set_defaults(func=status_command)
    cancel = commands.add_parser(
        "cancel",
        help="Cancel a submitted run's job after a confirmation.",
        description=(
            "Reads the job's state as 'experiment status' does and refuses a job that is not "
            "pending or running. Shows the scancel command and runs it only after a yes: a "
            "question on a terminal (the answer defaults to no), --yes elsewhere. It cancels "
            "the job of one run or training that 'experiment submit' or 'experiment train "
            "--submit' started. A grid, which is one job array, and an evaluation that the "
            "desktop app submitted have no such record and are refused: cancel them with scancel "
            "and the job's number."
        ),
    )
    _run_arguments(cancel)
    cancel.add_argument(
        "--yes",
        action="store_true",
        help="Cancel without asking, for scripts and other places without a terminal.",
    )
    cancel.set_defaults(func=cancel_command)
    fetch = commands.add_parser(
        "fetch",
        help="Copy a finished run's small files and write its run record.",
        description=(
            "Copies the run's small files (JSON, Parquet, logs, text) from the results "
            "folder its job script names (a training's: its run folder) to <to>/<run_id>/ "
            "and writes run-record.json (the run block of a capsule), experiment.json and, "
            "for a model run, job.json beside them. A run whose job has not ended is refused "
            "with its state; files are never written over. With the run id of a grid, it does "
            "this for every cell whose task has completed, from <out>/<cell run id>/ to "
            "<to>/<cell run id>/, and says for each cell whether it was fetched, was already "
            "there, is not finished or failed. Run it again to fetch the cells that end later; "
            "a file that differs from the run's is named and kept."
        ),
    )
    _run_arguments(fetch, "The run id that submit printed, or the run id of a grid.")
    fetch.add_argument(
        "--to",
        required=True,
        metavar="DIR",
        help="Folder to copy the run into (a leading ~ is expanded).",
    )
    fetch.add_argument(
        "--predictions",
        action="store_true",
        help=(
            "For a grid: also copy each cell's predicted boxes (boxes.parquet), which are left "
            "out otherwise. The fetch of one run always copies them."
        ),
    )
    fetch.add_argument(
        "--job-id",
        default=None,
        metavar="ID",
        help=(
            "For a grid whose script you submitted by hand, so that its record has no job "
            "number: the number sbatch printed. The cells then come without job.json, unless "
            "you put that number into the record."
        ),
    )
    fetch.set_defaults(func=fetch_command)
    grid = commands.add_parser(
        "grid",
        help="Write a grid of experiments as one Slurm job array; submit only with --submit.",
        description=(
            "A grid names a base experiment and its axes: the model, the agent count "
            "(max_agents), fault fields and per-agent fault fields. It is a file, or JSON text "
            "that starts with {. Every cell is an "
            "experiment and one task of one job array; the task map beside the script holds "
            "what differs per cell. The limits are printed before anything is written. "
            "Writes <out>/<run-id>.grid.json, the grid's record."
        ),
    )
    _plan_arguments(grid, grid=True)
    grid.add_argument(
        "--checkpoint",
        action="append",
        default=[],
        metavar="MODEL=PATH",
        help=(
            "The checkpoint file of one model of the grid, by model key; repeat for each. "
            "With a model axis this replaces --bind option-<checkpoint option>."
        ),
    )
    grid.add_argument(
        "--max-cells",
        type=int,
        default=GRID_MAX_CELLS,
        help=f"Refuse a grid with more cells than this; default {GRID_MAX_CELLS}.",
    )
    grid.add_argument(
        "--slurm-array-limit",
        type=int,
        default=1,
        metavar="N",
        help=f"How many cells run at once; default 1, at most {ARRAY_LIMIT_MAX}.",
    )
    grid.add_argument(
        "--submit",
        action="store_true",
        help=(
            "Also submit the array after a confirmation (as experiment submit asks) and "
            "record its job id. Every cell must be a new run under the out binding."
        ),
    )
    grid.add_argument(
        "--yes",
        action="store_true",
        help="With --submit: submit without asking, for places without a terminal.",
    )
    grid.add_argument(
        "--files-sha256",
        default=None,
        metavar="SHA256",
        help=(
            "With --submit: submit only when the job script and the task map planned now are "
            "the ones you read. Give what 'cat <script> <task map> | sha256sum' prints for the "
            "two files an earlier run without --submit wrote. The list of staged scene files, "
            "what a checkpoint file holds and the coperceive code the tasks run are not checked."
        ),
    )
    grid.set_defaults(func=grid_command)
    grid_status = commands.add_parser(
        "grid-status",
        help="The scheduler state of each cell of a submitted grid.",
        description=(
            "Asks Slurm (squeue and sacct, read only) for every task of the grid's job array "
            "and prints each cell's state with its axis values."
        ),
    )
    grid_status.add_argument(
        "--out",
        required=True,
        metavar="PATH",
        help="The out binding the grid was written with (a leading ~ is expanded).",
    )
    grid_status.add_argument("--run-id", required=True, help="The grid's run id.")
    grid_status.set_defaults(func=grid_status_command)
    grid_scores = commands.add_parser(
        "grid-scores",
        help="Collect the scores of a grid's finished cells in one file.",
        description=(
            "Every task of a grid scores its own run. This pools each cell's scenes as 'eval "
            "report' does, prints one line per cell and writes <out>/<run-id>.scores.json. A "
            "cell without a complete scored run is named with the reason. It runs no model and "
            "submits no job. Run it again when more cells have finished."
        ),
    )
    grid_scores.add_argument(
        "--out",
        required=True,
        metavar="PATH",
        help="The out binding the grid was written with (a leading ~ is expanded).",
    )
    grid_scores.add_argument("--run-id", required=True, help="The grid's run id.")
    grid_scores.set_defaults(func=grid_scores_command)
    from coperceive.models.experiment_train import add_train_parser

    add_train_parser(commands.add_parser)


def _plan_arguments(parser: argparse.ArgumentParser, *, grid: bool = False) -> None:
    if grid:
        parser.add_argument(
            "grid",
            metavar="GRID",
            help=(
                "The grid file (YAML or JSON), or the grid itself as JSON text: an argument that "
                "starts with { is always the grid, and a file it names is relative to the "
                "current folder."
            ),
        )
    else:
        parser.add_argument("experiment", metavar="FILE", help="The experiment file (JSON).")
    parser.add_argument(
        "--bind",
        action="append",
        default=[],
        metavar="NAME=PATH",
        help=(
            "Where a binding is on this cluster, by the job spec's names: scenes and out "
            "(required), manifest, python, logs, results, raw, media-<n>, artifacts, "
            "eval_config, plugin_python, option-<name>. Repeat for each."
        ),
    )
    parser.add_argument(
        "--run-id",
        default=None,
        help=(
            "Run id of the grid; a cell's run id adds its experiment's digits. Default grid "
            "and the current UTC time."
            if grid
            else "Run id; default the experiment id and the current UTC time."
        ),
    )
    parser.add_argument(
        "--option",
        action="append",
        default=[],
        metavar="K=V",
        help=(
            "A model option that names no path, as model run --option. Config overrides "
            "come from the experiment file's config.overrides, not from this option."
        ),
    )
    parser.add_argument("--slurm-partition", default=None, help="As model run --slurm-partition.")
    parser.add_argument(
        "--slurm-gres", default=None, help="This run's own GPU request, as model run."
    )
    parser.add_argument(
        "--slurm-constraint", default=None, help="This run's own node features, as model run."
    )
    parser.add_argument(
        "--slurm-scratch-template", default=None, help="As model run --slurm-scratch-template."
    )


def _run_arguments(
    parser: argparse.ArgumentParser, run_id_help: str = "The run id that submit printed."
) -> None:
    parser.add_argument("run_id", metavar="RUN_ID", help=run_id_help)
    parser.add_argument(
        "--out",
        required=True,
        metavar="PATH",
        help="The out binding the run was submitted with (a leading ~ is expanded).",
    )


def guarded(action: Callable[[argparse.Namespace], None], args: argparse.Namespace) -> None:
    try:
        action(args)
    except (CoperceiveError, SchedulerError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1) from None


def plan_command(args: argparse.Namespace) -> None:
    guarded(_plan_only, args)


def submit_command(args: argparse.Namespace) -> None:
    guarded(_submit, args)


def status_command(args: argparse.Namespace) -> None:
    guarded(_status, args)


def cancel_command(args: argparse.Namespace) -> None:
    guarded(_cancel, args)


def fetch_command(args: argparse.Namespace) -> None:
    guarded(_fetch, args)


def grid_command(args: argparse.Namespace) -> None:
    from coperceive.models.experiment_grid import run_grid

    guarded(run_grid, args)


def grid_status_command(args: argparse.Namespace) -> None:
    from coperceive.models.experiment_grid import grid_status

    guarded(grid_status, args)


def grid_scores_command(args: argparse.Namespace) -> None:
    from coperceive.models.experiment_grid_scores import grid_scores

    guarded(grid_scores, args)


# -- the experiment file -------------------------------------------------------------------


def load_experiment(path: Path) -> Experiment:
    """The experiment in ``path``: an experiment block, or a version 2 card holding one.
    A block without ``id`` gets the id of its content; a block with one must match it."""
    try:
        with path.open("rb") as handle:
            data = handle.read(_EXPERIMENT_MAX_BYTES + 1)
    except OSError as exc:
        raise ExperimentError(f"The experiment file cannot be read: {exc}") from None
    if len(data) > _EXPERIMENT_MAX_BYTES:
        raise ExperimentError(
            f"{path} is larger than {_EXPERIMENT_MAX_BYTES} bytes; an experiment file is one "
            "small JSON object."
        )
    try:
        document: object = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ExperimentError(f"{path} is not a JSON file ({exc}).") from None
    return experiment_from_document(document, str(path))


def experiment_from_document(document: object, path: str) -> Experiment:
    """The experiment of a decoded experiment file or capsule; ``path`` names it in errors."""
    card = cast(dict[str, object], document) if isinstance(document, dict) else {}
    if card.get("schema") == "coperceive-repro-card":
        problems = validate_card(card)
        if problems:
            what = f"{path} is a repro card that does not check"
            raise ExperimentError(problem_lines(what, problems))
        document = card.get("experiment")
        if document is None:
            raise ExperimentError(
                f"{path} is a repro card without an experiment block. Use a version 2 card "
                "(a capsule) or an experiment file."
            )
    if not isinstance(document, dict):
        raise ExperimentError(f"{path} holds no JSON object; an experiment is one object.")
    block = cast(dict[str, object], document)
    # A block without an id is checked under a placeholder id, then gets its content's id.
    problems = validate_experiment(block if "id" in block else {**block, "id": "exp-" + "0" * 12})
    if problems:
        what = f"{path}: the experiment does not fit the format"
        raise ExperimentError(problem_lines(what, problems))
    if "id" not in block:
        block = {**block, "id": experiment_id(block)}
    try:
        return Experiment.from_json(block)
    except ReproError as exc:
        raise ExperimentError(f"{path}: {exc}") from None


def problem_lines(what: str, problems: Sequence[str], limit: int = 10) -> str:
    """Every problem on a line of its own (the first ``limit`` and a count of the rest), so
    one run shows all that is wrong."""
    lines = [f"{what} ({len(problems)} problems):" if len(problems) > 1 else f"{what}:"]
    lines += [f"  {problem}" for problem in problems[:limit]]
    if len(problems) > limit:
        lines.append(f"  ... and {len(problems) - limit} more")
    return "\n".join(lines)


def parse_bindings(values: Sequence[str]) -> dict[str, Path]:
    """``--bind NAME=PATH`` values by name, in the order given; ``scenes`` and ``out`` are
    required and ``media-<n>`` must count up from 1. A leading ``~`` is expanded."""
    bindings: dict[str, Path] = {}
    for item in values:
        name, sep, value = item.partition("=")
        if not sep or not name or not value:
            raise ExperimentError(f"--bind expects NAME=PATH, got {item!r}.")
        if name == "coperceive":
            raise ExperimentError(
                "--bind coperceive: the job runs the coperceive that plans it, so that "
                "binding cannot be set. Run this command from the coperceive you want."
            )
        if name not in _PATH_FLAGS and not _MEDIA.fullmatch(name) and not _OPTION.fullmatch(name):
            raise ExperimentError(
                f"--bind {name}: not a binding name. Use one of {', '.join(_PATH_FLAGS)}, "
                "media-<n> or option-<name>."
            )
        if name in bindings:
            raise ExperimentError(f"--bind {name} is given twice; give each binding once.")
        bindings[name] = Path(value).expanduser()
    for required in ("scenes", "out"):
        if required not in bindings:
            raise ExperimentError(
                f"Bind the {required} folder with --bind {required}=PATH: an experiment holds "
                "no paths."
            )
    media = sorted(int(m.group(1)) for name in bindings if (m := _MEDIA.fullmatch(name)))
    if media != list(range(1, len(media) + 1)):
        raise ExperimentError("Number the media bindings media-1, media-2, ... without a gap.")
    return bindings


def default_run_id(experiment: Experiment) -> str:
    return f"{experiment.id}-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"


def model_run_argv(
    experiment: Experiment,
    bindings: Mapping[str, Path],
    *,
    run_id: str,
    options: Sequence[str] = (),
    slurm: Mapping[str, str | None] | None = None,
) -> list[str]:
    """The ``coperceive model run`` arguments that run ``experiment`` as one Slurm job.

    Every value is passed as ``--flag=value``, so a value that starts with ``-`` stays a
    value. The job is always scored (``--evaluate``) and never forced.
    """
    _check_supported(experiment)
    plugin = experiment.model.plugin
    argv: list[str] = []
    if "manifest" in bindings:
        argv.append(f"--manifest={bindings['manifest']}")
    elif plugin.startswith("-"):
        raise ExperimentError(f"Plugin name {plugin!r} starts with '-'; bind the manifest.")
    else:
        argv.append(plugin)
    argv += [f"--scenes={bindings['scenes']}", f"--out={bindings['out']}"]
    argv += [f"--run-id={run_id}", f"--model={experiment.model.key}"]
    if experiment.split.scene_ids is not None:
        argv.append("--scene-ids=" + ",".join(experiment.split.scene_ids))
    for name in ("raw", "artifacts"):
        if name in bindings:
            argv.append(f"{_PATH_FLAGS[name]}={bindings[name]}")
    for index in range(1, 1000):
        if f"media-{index}" not in bindings:
            break
        argv.append(f"--media-root={bindings[f'media-{index}']}")
    # The options that name a path first, in one fixed order whatever the binding order:
    # checkpoint, then ckpt_root, then the others by name. Then the other options, in the
    # order given. The desktop app's plan writes them in this order, so both jobs agree.
    bound = [
        (match.group(1), path)
        for name, path in bindings.items()
        if (match := _OPTION.fullmatch(name)) is not None
    ]
    bound.sort(key=lambda item: (_PATH_OPTION_ORDER.get(item[0], 2), item[0]))
    given: list[str] = []
    for name, path in bound:
        given.append(name)
        argv.append(f"--option={name}={path}")
    for item in options:
        given.append(item.partition("=")[0])
        argv.append(f"--option={item}")
    if CONFIG_OVERRIDES in given:
        raise ExperimentError(
            f"The {CONFIG_OVERRIDES} option of an experiment's job comes from the experiment "
            "file's config.overrides, so that the experiment says what ran. Write the "
            "overrides there and leave out this option."
        )
    twice = sorted({name for name in given if given.count(name) > 1})
    if twice:
        raise ExperimentError(f"Option {twice[0]} is given twice; give each option once.")
    text = overrides_text(experiment)
    if text:
        argv.append(f"--option={CONFIG_OVERRIDES}={text}")
    argv.append("--evaluate")
    if experiment.eval.protocol is not None:
        argv.append(f"--protocol={experiment.eval.protocol}")
    if experiment.eval.preset is not None:
        argv.append(f"--eval-preset={experiment.eval.preset.id}")
    if experiment.fault is not None:
        spec = PerturbationSpec.from_json(experiment.fault)
        text = json.dumps(spec.to_json(), sort_keys=True, separators=(",", ":"))
        argv.append(f"--perturb={text}")
    for name in ("eval_config", "plugin_python"):
        if name in bindings:
            argv.append(f"{_PATH_FLAGS[name]}={bindings[name]}")
    argv.append("--slurm")
    for name in ("python", "logs", "results"):
        if name in bindings:
            argv.append(f"{_PATH_FLAGS[name]}={bindings[name]}")
    for key, flag in _SLURM_FLAGS:
        value = (slurm or {}).get(key)
        if value is not None:
            argv.append(f"{flag}={value}")
    return argv


def overrides_text(experiment: Experiment) -> str:
    """The experiment's ``config.overrides`` as the one option value the job carries
    (canonical JSON sorted by path; empty for none). The format's problems are refused."""
    items = [
        config_overrides.Override(item.path, item.value) for item in experiment.config.overrides
    ]
    try:
        text = config_overrides.canonical(items)
        config_overrides.parse(text)
    except config_overrides.OverridesError as exc:
        raise ExperimentError(f"config.overrides: {exc}") from None
    return text


def _check_supported(experiment: Experiment) -> None:
    """What a ``model run`` job cannot honour is refused, never dropped: a training, or an
    evaluation preset that this coperceive does not have or whose rules have changed. Config
    overrides are refused by ``check_bound`` for a model that takes none."""
    if experiment.train is not None:
        raise ExperimentError(TRAINING_REFUSED)
    preset = experiment.eval.preset
    if preset is not None:
        try:
            built_in = get_preset(preset.id)
        except PresetError as exc:
            raise ExperimentError(
                f"The experiment names the evaluation preset {preset.id}, which this "
                f"coperceive does not have: {exc}."
            ) from None
        if built_in.sha256 != preset.sha256:
            raise ExperimentError(
                f"The experiment names evaluation preset {preset.id} with sha256 "
                f"{preset.sha256}, but this coperceive's {preset.id} has sha256 "
                f"{built_in.sha256}: its rules are not the ones the experiment was written "
                "for. Plan it with the coperceive it was written with, or write the "
                "experiment again with this preset."
            )
    ids = experiment.split.scene_ids
    if ids is not None and not ids:
        raise ExperimentError("split.scene_ids is an empty list; list the scenes, or use null.")
    if ids is not None and any("," in scene_id for scene_id in ids):
        raise ExperimentError("A scene id with a ',' cannot be selected by model run.")
    fault_seed: object = None if experiment.fault is None else experiment.fault.get("seed", 0)
    if experiment.seeds.fault != fault_seed:
        raise ExperimentError(
            f"seeds.fault is {experiment.seeds.fault}, but the fault spec's seed is "
            f"{fault_seed}. Make them the same (null when there is no fault spec)."
        )


def check_bound(
    experiment: Experiment, manifest: Manifest, options: RunOptions, scenes: Path
) -> list[str]:
    """Hold the experiment's facts against the bound files. A fact that does not hold is
    refused; a file hash that only identifies the manifest's version is a note."""
    notes: list[str] = []
    model = experiment.model
    if manifest.name != model.plugin:
        raise ExperimentError(
            f"The bound manifest is plugin {manifest.name}, the experiment names {model.plugin}."
        )
    spec = select_model(manifest, model.key)
    if experiment.config.overrides and CONFIG_OVERRIDES not in spec.options:
        raise ExperimentError(
            f"The experiment overrides values of the model's config, but model {model.key} "
            f"of plugin {manifest.name} takes no config overrides (its manifest declares no "
            f"{CONFIG_OVERRIDES} option). Set config.overrides to [] to run the checkpoint's "
            "own config."
        )
    if model.plugin_version is not None and model.plugin_version != manifest.version:
        notes.append(
            f"the experiment names plugin version {model.plugin_version}, the manifest is "
            f"{manifest.version}"
        )
    if model.manifest_sha256 is not None and model.manifest_sha256 != manifest_sha256(manifest):
        notes.append(
            "the manifest file is not the one the experiment names (another sha256): the "
            f"plan uses it as it is now, so read model {model.key}'s entry"
        )
    dataset = experiment.dataset.manifest_sha256
    if dataset is not None and file_sha256(scenes / "dataset.json") != dataset:
        raise ExperimentError(
            f"{scenes / 'dataset.json'} is missing or is not the dataset file the experiment "
            "names (dataset.manifest_sha256); bind the scenes the experiment was written for."
        )
    split = experiment.split
    selected = split.scene_ids
    if selected is None:
        selected = tuple(path.name for path in scene_directories(scenes))
    if split.scene_count is not None and split.scene_count != len(selected):
        raise ExperimentError(
            f"The experiment has {split.scene_count} scenes, the plan selects {len(selected)}."
        )
    if split.scene_ids_sha256 not in (None, scene_ids_sha256(selected)):
        raise ExperimentError(
            "The selected scene ids are not the ones split.scene_ids_sha256 names; bind the "
            "scenes the experiment was written for."
        )
    option = spec.checkpoint.option if spec.checkpoint is not None else None
    notes += _check_checkpoint(experiment, option, check_options(spec, options.options))
    wanted = experiment.eval.config_sha256
    if wanted is not None:
        config, _preset = resolve_scoring(
            options.eval_config,
            options.eval_protocol,
            options.eval_preset,
            preset_flag="--eval-preset",
            config_flag="--eval-config",
        )
        if config_sha256(config) != wanted:
            raise ExperimentError(
                "The evaluation config (the eval_config binding, eval.protocol or eval.preset) "
                "is not the one eval.config_sha256 names; bind the config file it was written "
                "with."
            )
    if split.listing_sha256 is not None:
        notes.append("split.listing_sha256 is not checked when a job is planned")
    if experiment.checkpoint.sha256 is not None:
        notes.append(
            "checkpoint.sha256 is not checked: a run records its checkpoint's md5, which "
            "fetch compares with checkpoint.md5"
        )
    if experiment.config.base_sha256 is not None and CONFIG_OVERRIDES not in spec.options:
        notes.append(
            "config.base_sha256 is not checked when a job is planned: this model's plugin "
            "cannot read the checkpoint's own config"
        )
    if model.code is not None:
        notes.append(
            "model.code is not checked when a job is planned; fetch warns when the plugin "
            "reports another commit"
        )
    return notes


def _check_checkpoint(
    experiment: Experiment, option: str | None, effective: Mapping[str, object]
) -> list[str]:
    """Hold the experiment's checkpoint facts against the bound file; a note on where a
    checkpoint that ``model package`` wrote came from."""
    wanted = experiment.checkpoint
    if option is None:
        if wanted.file_name is not None or wanted.size_bytes is not None:
            raise ExperimentError(
                f"The experiment names a checkpoint file, but model {experiment.model.key} "
                "takes none; set checkpoint.file_name and checkpoint.size_bytes to null."
            )
        return []
    value = effective.get(option)
    if not isinstance(value, str) or not value:
        return []  # plan_sbatch refuses a model without its checkpoint file, naming the option
    path = Path(value).expanduser()
    if wanted.file_name is not None and wanted.file_name != path.name:
        raise ExperimentError(
            f"The checkpoint is {path.name}, the experiment names {wanted.file_name}; bind "
            f"option-{option} to the checkpoint the experiment was written for."
        )
    size = path.stat().st_size if path.is_file() else None
    if wanted.size_bytes is not None and size is not None and size != wanted.size_bytes:
        raise ExperimentError(
            f"The checkpoint {path.name} has {size} bytes, the experiment names "
            f"{wanted.size_bytes}; bind option-{option} to the checkpoint it was written for."
        )
    note = provenance_note(path)
    return [] if note is None else [note]


def file_sha256(path: Path) -> str | None:
    if not path.is_file():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


# -- plan and submit -----------------------------------------------------------------------


def _planned(
    args: argparse.Namespace, *, new_run: bool
) -> tuple[Experiment, PlannedJob, Manifest, str]:
    experiment = load_experiment(Path(args.experiment))
    bindings = parse_bindings(list(args.bind))
    run_id = validate_run_id(str(args.run_id) if args.run_id else default_run_id(experiment))
    out = bindings["out"]
    record = submission_path(out, run_id)
    if record.exists():
        raise ExperimentError(
            f"Run {run_id} was submitted already ({record}); its job script stays as it is. "
            "Choose another --run-id, or leave it out for a new one."
        )
    if new_run and (out / run_id).exists():
        raise ExperimentError(
            f"{out / run_id} exists: submit always starts a new run and never writes over "
            "one. Choose another --run-id, or leave it out for a new one."
        )
    slurm = {key: getattr(args, key) for key, _flag in _SLURM_FLAGS}
    argv = model_run_argv(
        experiment, bindings, run_id=run_id, options=list(args.option), slurm=slurm
    )
    run_args = run_arguments(argv)
    manifest, options = prepare_run(run_args)
    notes = check_bound(experiment, manifest, options, bindings["scenes"])
    diff = checked_config(experiment, manifest, options)
    print(f"experiment {experiment.id}")
    for note in notes:
        print(f"note: {note}")
    if diff is not None:
        print("\n".join(config_overrides.diff_lines(diff)))
    print("same job as: coperceive model run " + shlex.join(argv))
    job = plan_slurm(run_args, manifest, options)
    print_planned(job)
    return experiment, job, manifest, run_id


def checked_config(
    experiment: Experiment, manifest: Manifest, options: RunOptions
) -> config_overrides.Diff | None:
    """The plugin's check of the experiment's overrides against the checkpoint's own config,
    before anything is written, and of ``config.base_sha256`` when the experiment names one.
    None for a model whose plugin cannot read its config, or nothing to check."""
    spec = select_model(manifest, experiment.model.key)
    wanted = experiment.config.base_sha256
    if CONFIG_OVERRIDES not in spec.options or (not experiment.config.overrides and not wanted):
        return None
    try:
        diff = config_diff(
            manifest, spec, check_options(spec, options.options), options.plugin_python
        )
    except config_overrides.OverridesError as exc:
        raise ExperimentError(str(exc)) from None
    if wanted is not None and diff.base_sha256 != wanted:
        raise ExperimentError(
            f"The checkpoint's own config has sha256 {diff.base_sha256}, the experiment names "
            f"config.base_sha256 {wanted}: its overrides were written for another config. "
            "Bind the checkpoint the experiment was written for."
        )
    return diff


def _plan_only(args: argparse.Namespace) -> None:
    _planned(args, new_run=False)


def _submit(args: argparse.Namespace) -> None:
    experiment, job, manifest, run_id = _planned(args, new_run=True)
    # Absolute: a relative path that starts with '-' would be an option to sbatch.
    script = job.files.script.resolve()
    command = shlex.join(["sbatch", str(script)])
    if not confirmed(command, bool(args.yes)):
        raise ExperimentError("Nothing was submitted.")
    job_id = submit(script)
    print(f"job {job_id}")
    spec = select_model(manifest, experiment.model.key)
    record = {
        "format": SUBMISSION_FORMAT,
        "format_version": SUBMISSION_VERSION,
        "run_id": run_id,
        "job_id": job_id,
        "job_name": job.plan.job_name,
        "submitted_utc": utc_now(),
        "script": str(script),
        "script_sha256": hashlib.sha256(job.plan.script.encode("utf-8")).hexdigest(),
        "logs": str(job.logs_dir),
        "results": str(job.results_dir),
        "model_method": spec.zoo.method if spec.zoo is not None else None,
        "experiment": experiment.to_json(),
    }
    path = job.files.script.parent / f"{run_id}{SUBMISSION_SUFFIX}"
    try:
        path.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    except OSError as exc:
        raise ExperimentError(
            f"Job {job_id} is submitted and will run, but {path} could not be written ({exc}). "
            "experiment status and fetch read that file; cancel the job with scancel "
            f"{job_id} if you cannot write it."
        ) from None
    print(f"wrote {path}")


def confirmed(
    command: str,
    yes: bool,
    *,
    question: str = _SUBMIT_QUESTION,
    no_terminal: str = _SUBMIT_NO_TERMINAL,
) -> bool:
    """True after an explicit yes: ``--yes``, or "y" typed on a terminal. Anything else,
    an empty line or the end of input included, is no. ``{command}`` in the two texts is the
    command; the defaults are the ones of a submission."""
    if yes:
        return True
    if not sys.stdin.isatty():
        raise ExperimentError(no_terminal.format(command=command))
    sys.stderr.write(question.format(command=command))
    sys.stderr.flush()
    return sys.stdin.readline().strip().lower() in {"y", "yes"}


def submission_path(out: Path, run_id: str) -> Path:
    return out / SLURM_DIR / f"{validate_run_id(run_id)}{SUBMISSION_SUFFIX}"


def read_submission(out: Path, run_id: str) -> dict[str, object]:
    path = submission_path(out, run_id)
    if not path.is_file():
        raise ExperimentError(
            f"No submission of run {run_id} under {out}: {path} does not exist. status, cancel "
            "and fetch take runs that 'coperceive experiment submit' started. For the cells of a "
            "grid, give the grid's own run id and the --out it was planned with: fetch takes "
            "them all, and grid-status shows their states."
        )
    try:
        record: object = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise ExperimentError(f"{path} is not JSON ({exc}).") from None
    keys = ("run_id", "job_id", "job_name", "logs", "results")
    data = cast(dict[str, object], record) if isinstance(record, dict) else {}
    if (
        data.get("format") != SUBMISSION_FORMAT
        or data.get("format_version") != SUBMISSION_VERSION
        or not all(isinstance(data.get(key), str) for key in keys)
        or data.get("run_id") != run_id
        or _JOB_ID.fullmatch(str(data.get("job_id"))) is None
        or not isinstance(data.get("experiment"), dict)
        # fetch writes it as experiment.json, an experiment block of a capsule
        or bool(validate_experiment(data["experiment"]))
    ):
        raise ExperimentError(
            f"{path} is not a submission record of this coperceive; it was changed or written "
            "by something else."
        )
    return data


# -- status, cancel and fetch --------------------------------------------------------------


def scheduler_command(argv: list[str], stdin: str | None = None) -> str:
    """Run one Slurm command on this machine as an argv list; its standard output."""
    try:
        done = subprocess.run(  # noqa: S603 - argv list, no shell
            argv,
            input=stdin,
            capture_output=True,
            text=True,
            timeout=_SCHEDULER_TIMEOUT_S,
            check=False,
        )
    except FileNotFoundError:
        raise SchedulerError(
            f"{argv[0]} is not on PATH. Run this command on the cluster, where Slurm's "
            "commands are."
        ) from None
    except subprocess.TimeoutExpired:
        raise SchedulerError(
            f"{argv[0]} did not answer within {_SCHEDULER_TIMEOUT_S} s; try again later."
        ) from None
    if done.returncode != 0:
        message = done.stderr.strip() or "no message"
        raise SchedulerError(f"{argv[0]} failed with exit {done.returncode}: {message}")
    return done.stdout


def _job_state(record: Mapping[str, object]) -> tuple[JobState, str]:
    return SlurmAdapter(scheduler_command).job_state(str(record["job_id"]))


def _state_text(state: JobState, word: str) -> str:
    if word:
        return f"{state.value} (Slurm: {word})"
    return f"{state.value} (Slurm has no record of the job)"


def _status(args: argparse.Namespace) -> None:
    record = read_submission(Path(args.out).expanduser(), str(args.run_id))
    state, word = _job_state(record)
    print(f"run {record['run_id']}: job {record['job_id']} is {_state_text(state, word)}")


def _cancel(args: argparse.Namespace) -> None:
    out = Path(args.out).expanduser()
    given = validate_run_id(str(args.run_id))
    if not submission_path(out, given).is_file():
        from coperceive.models.experiment_grid import grid_record_path

        grid = given if grid_record_path(out, given).is_file() else array_run_id(given)
        if grid is not None and grid_record_path(out, grid).is_file():
            command = ["coperceive", "experiment", "grid-status", f"--out={out}", "--run-id", grid]
            raise ExperimentError(
                f"Nothing was cancelled: {given} belongs to the grid {grid}, whose cells are one "
                "job array, and this command cancels a run with a job of its own. "
                f"{shlex.join(command)} names the array's job; scancel and that number cancel "
                "every cell."
            )
    record = read_submission(out, given)
    run_id, job_id = str(record["run_id"]), str(record["job_id"])
    state, word = _job_state(record)
    reads = f"job {job_id} of run {run_id} is {_state_text(state, word)}"
    status = shlex.join(["coperceive", "experiment", "status", run_id, f"--out={out}"])
    if state in _ENDED:
        raise ExperimentError(
            f"Nothing was cancelled: {reads}, so there is nothing to cancel. 'coperceive "
            "experiment fetch' copies what the job left."
        )
    if state is JobState.UNKNOWN:
        raise ExperimentError(
            f"Nothing was cancelled: {reads}, and only a pending or running job is cancelled. "
            f"Ask again later with {status}"
        )
    print(reads)
    command = shlex.join(cancel_argv(job_id))
    if not confirmed(
        command,
        bool(args.yes),
        question="The job is cancelled with: {command}\nCancel it? [y/N] ",
        no_terminal=(
            "Nothing was cancelled. This command asks before it runs {command} and this is not "
            "a terminal: run it again with --yes to cancel the job."
        ),
    ):
        raise ExperimentError("Nothing was cancelled.")
    try:
        SlurmAdapter(scheduler_command).cancel(job_id)
    except SchedulerError as exc:
        reason = str(exc).rstrip(".")
        raise ExperimentError(
            f"Slurm did not confirm that job {job_id} is cancelled: {reason}. Look at its state "
            f"with {status} and, if it still waits or runs, cancel it again."
        ) from None
    print(f"asked Slurm to cancel job {job_id} with: {command}")
    print(f"see its state with {status}")


def _fetch(args: argparse.Namespace) -> None:
    out = Path(args.out).expanduser()
    given = validate_run_id(str(args.run_id))
    if not submission_path(out, given).is_file():
        from coperceive.models.experiment_fetch import fetch_grid
        from coperceive.models.experiment_grid import grid_record_path

        if grid_record_path(out, given).is_file():
            fetch_grid(args, out, given)
            return
        grid = array_run_id(given)
        if grid is not None and grid_record_path(out, grid).is_file():
            command = ["coperceive", "experiment", "fetch", grid, f"--out={out}", f"--to={args.to}"]
            raise ExperimentError(
                f"{given} is a cell of the grid {grid}, whose cells are fetched together: run "
                f"{shlex.join(command)}"
            )
    if args.predictions or args.job_id is not None:
        raise ExperimentError(
            f"--predictions and --job-id are for a grid, and there is no grid {given} under "
            f"{out}. The fetch of one run copies its boxes and knows its job: leave them out."
        )
    record = read_submission(out, given)
    run_id, job_id = str(record["run_id"]), str(record["job_id"])
    state, word = _job_state(record)
    if state not in _ENDED:
        raise ExperimentError(
            f"Run {run_id} is not finished: job {job_id} is {_state_text(state, word)}. fetch "
            f"copies a run once its job has ended; check with 'coperceive experiment status "
            f"{run_id} --out {out}'."
        )
    # A training writes into its run folder <out>/<run_id> directly; a model run's job copies
    # its results to <results>/<job id>/<run_id>.
    training = record.get("kind") == TRAIN_KIND
    source = Path(str(record["results"])) / ("" if training else job_id) / run_id
    if not source.is_dir():
        log = Path(str(record["logs"])) / f"{record['job_name']}-{job_id}"
        raise ExperimentError(
            f"Job {job_id} ended ({state.value}) but {source} does not exist: nothing came "
            f"home. Read the job's log, {log}.out and {log}.err."
        )
    target = Path(args.to).expanduser() / run_id
    if target.exists() and any(target.iterdir()):
        raise ExperimentError(
            f"{target} already holds files and fetch never writes over them. Choose another "
            "--to, or move that folder away."
        )
    # Everything that can refuse the run is read from the results folder first, so a
    # refused fetch writes nothing.
    if training:
        from coperceive.models.experiment_train import training_run_record

        provenance: dict[str, object] = {}
        run = training_run_record(record, state, source)
    else:
        provenance = run_provenance(source / "run.json", job_id)
        run = run_record(run_id, job_id, provenance, source)
    experiment = cast(dict[str, object], record.get("experiment"))
    spec = job_spec_path(out, run_id)
    try:
        target.mkdir(parents=True, exist_ok=True)
        copied, skipped = copy_small_files(source, target)
        _write_json(target / RUN_RECORD_FILE, run.to_json())
        _write_json(target / EXPERIMENT_FILE, experiment)
        if spec.is_file():
            shutil.copyfile(spec, target / JOB_SPEC_FILE)
    except OSError as exc:
        raise ExperimentError(
            f"fetch stopped while it wrote {target} ({exc}). That folder holds what this fetch "
            "wrote so far: remove it, then fetch again."
        ) from None
    print(f"copied {copied} files from {source} to {target}")
    for name, reason in skipped:
        print(f"not copied: {name} ({reason})")
    print(f"wrote {target / RUN_RECORD_FILE}")
    if run.training is not None:
        count = len(run.training.checkpoints)
        best = run.training.best or "none"
        print(f"run {run_id}: {run.status}, {count} checkpoints, best {best}")
        return
    counts = run.counts
    print(
        f"run {run_id}: {run.status}, scenes {counts.scenes} frames {counts.frames_run} "
        f"cached {counts.cache_hits} boxes {counts.boxes_written}"
    )
    for warning in fetch_warnings(record, experiment, provenance, run):
        print(f"warning: {warning}", file=sys.stderr)


def copy_small_files(source: Path, target: Path) -> tuple[int, list[tuple[str, str]]]:
    """Copy the ``small_files`` of ``source`` to the same place under ``target``. Returns
    the number copied and each file left out with the reason."""
    files, skipped = small_files(source)
    for name in files:
        (target / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / name, target / name)
    return len(files), skipped


def small_files(source: Path) -> tuple[list[PurePosixPath], list[tuple[str, str]]]:
    """The regular files under ``source`` whose kind is in ``FETCH_SUFFIXES`` and whose size
    is at most ``FETCH_MAX_BYTES``, relative to it, and each file left out with the reason.
    A link is never followed."""
    found: list[PurePosixPath] = []
    skipped: list[tuple[str, str]] = []
    for directory, folders, files in os.walk(source):
        base = Path(directory)
        for name in sorted(folders):
            if (base / name).is_symlink():
                skipped.append(((base / name).relative_to(source).as_posix(), "a link"))
        for name in sorted(files):
            path = base / name
            relative = path.relative_to(source)
            reason = _not_fetched(path)
            if reason is not None:
                skipped.append((relative.as_posix(), reason))
            else:
                found.append(PurePosixPath(relative.as_posix()))
    return found, skipped


def _not_fetched(path: Path) -> str | None:
    """Why fetch leaves the file ``path`` out, or None when it copies it."""
    if path.is_symlink():
        return "a link"
    if not path.is_file():
        return "not a regular file"  # a pipe or a device: copying could block or never end
    if path.suffix.lower() not in FETCH_SUFFIXES:
        return "not a result file"
    if path.stat().st_size > FETCH_MAX_BYTES:
        return f"over {FETCH_MAX_BYTES} bytes"
    return None


def run_provenance(path: Path, job_id: str) -> dict[str, object]:
    if not path.is_file() or _not_fetched(path) is not None:
        raise ExperimentError(
            f"Job {job_id} left no run.json that fetch copies ({path} is missing, a link or "
            "too large), so there is no run to record. Read the job's log."
        )
    try:
        meta: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ExperimentError(
            f"Job {job_id} left no readable run.json ({exc}), so there is no run to record."
        ) from None
    provenance = cast(dict[str, object], meta).get("provenance") if isinstance(meta, dict) else None
    if not isinstance(provenance, dict):
        raise ExperimentError(f"{path} has no provenance: it was not written by model run.")
    return cast(dict[str, object], provenance)


def run_record(
    run_id: str,
    job_id: str,
    provenance: Mapping[str, object],
    folder: Path,
    array_task_id: int | None = None,
) -> RunRecord:
    """The ``run`` block of a capsule, built field by field from ``run.json``'s provenance
    and the run's files in ``folder`` (the ones fetch copies). ``array_task_id`` is the task
    of a job array the run was. A value that the format cannot hold is ``None``, never
    copied."""

    def text(key: str, kind: str) -> object:
        value = provenance.get(key)
        return value if isinstance(value, str) and fits(value, kind) else None

    def count(value: object) -> object:
        ok = isinstance(value, int) and not isinstance(value, bool) and value >= 0
        return value if ok else None

    status = provenance.get("status")
    if status not in ("complete", "partial", "failed"):
        raise ExperimentError(f"run.json of run {run_id} records no run status.")
    completed = provenance.get("completed_scenes")
    raw_timings = provenance.get("timings")
    timings: Mapping[str, object] = {}
    if isinstance(raw_timings, dict):
        timings = cast(Mapping[str, object], raw_timings)
    trained = provenance.get("trained_with_noise")
    rows = None
    if isinstance(trained, dict):
        items = cast(dict[str, object], trained).items()
        rows = [{"name": name, "value": value} for name, value in sorted(items)]
    block = {
        "run_id": run_id,
        "status": status,
        "started_utc": text("started_utc", "utc_or_null"),
        "ended_utc": text("ended_utc", "utc_or_null"),
        "scheduler": {"kind": "slurm", "job_id": job_id, "array_task_id": array_task_id},
        "hardware": {"gpu": text("gpu", "label_or_null")},
        # The tree the job ran, as run.json records it: it may have changed since the job was
        # planned; the job spec beside the record holds the commit it was planned with.
        "code": {
            **recorded_code(provenance).run_code(),
            "plugin_commit": text("git_commit", "commit_or_null"),
        },
        "counts": {
            "scenes": len(cast(list[object], completed)) if isinstance(completed, list) else None,
            "frames_run": count(provenance.get("frames_run")),
            "cache_hits": count(provenance.get("cache_hits")),
            "boxes_written": count(provenance.get("boxes_written")),
        },
        "timings": {name: _seconds(timings.get(name)) for name in _TIMINGS},
        "outputs": {"boxes": _box_digests(folder)},
        "eval_noise": text("eval_noise", "label_or_null"),
        "trained_with_noise": rows,
        "loaded_model": text("loaded_model", "label_or_null"),
    }
    try:
        return RunRecord.from_json(block)
    except ReproError as exc:
        raise ExperimentError(f"The run record of run {run_id} cannot be written: {exc}") from None


def _seconds(value: object) -> float | int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if math.isfinite(value) and value >= 0 else None


def _box_digests(folder: Path) -> list[dict[str, object]] | None:
    """One digest per scene's ``boxes.parquet``; None (not hashed) when a scene folder's
    name is not a scene id the format can hold."""
    import pyarrow.parquet as pq

    digests: list[dict[str, object]] = []
    for path in sorted(folder.glob("*/boxes.parquet")):
        if path.parent.is_symlink() or _not_fetched(path) is not None:
            continue  # not copied, so not described
        scene_id = path.parent.name
        try:
            rows = pq.read_table(path).num_rows
        except Exception as exc:  # pyarrow error types are not in the stubs
            raise ExperimentError(f"{path} is not a readable Parquet file ({exc}).") from None
        if not fits(scene_id, "name"):
            return None
        digests.append({"scene_id": scene_id, "sha256": file_sha256(path), "rows": rows})
    return digests


def fetch_warnings(
    record: Mapping[str, object],
    experiment: Mapping[str, object],
    provenance: Mapping[str, object],
    run: RunRecord,
) -> list[str]:
    """What the run did that the experiment did not ask for: another checkpoint, a loaded
    model that is not the model the key stands for, or code at another commit."""
    warnings: list[str] = []
    model = cast(Mapping[str, object], experiment.get("model") or {})
    code = model.get("code")
    wanted_commit = None
    if isinstance(code, dict):
        wanted_commit = cast(Mapping[str, object], code).get("commit")
    reported = provenance.get("git_commit")
    imported = provenance.get("code_commit")
    if isinstance(wanted_commit, str) and "code_commit" in provenance:
        # The commit the plugin checked and imported its model code from: compared in full.
        if imported is None:
            warnings.append(
                "the run imported the model code installed in its environment, not the "
                f"experiment's model code at commit {wanted_commit} (the run named no code "
                "folder)"
            )
        elif imported != wanted_commit:
            warnings.append(
                f"the run imported model code at commit {imported}, the experiment names "
                f"model code at commit {wanted_commit}"
            )
    elif isinstance(wanted_commit, str) and isinstance(reported, str) and reported:
        # The plugin may report a shortened commit: one that starts the other is the same.
        if not (wanted_commit.startswith(reported) or reported.startswith(wanted_commit)):
            warnings.append(
                f"the plugin reported code at commit {reported}, the experiment names model "
                f"code at commit {wanted_commit}"
            )
    wanted = cast(Mapping[str, object], experiment.get("checkpoint") or {}).get("md5")
    loaded = provenance.get("checkpoint")
    md5 = cast(Mapping[str, object], loaded).get("md5") if isinstance(loaded, dict) else None
    if isinstance(wanted, str) and md5 != wanted:
        warnings.append(
            f"the run loaded a checkpoint with md5 {md5}, the experiment names {wanted}"
        )
    method = record.get("model_method")
    if isinstance(method, str) and run.loaded_model is not None and run.loaded_model != method:
        warnings.append(
            f"the run loaded model {run.loaded_model}, but its model key stands for {method}: "
            "the checkpoint is not that model's"
        )
    return warnings


def json_text(document: object) -> str:
    return json.dumps(document, indent=2, sort_keys=True) + "\n"


def _write_json(path: Path, document: object) -> None:
    path.write_text(json_text(document), encoding="utf-8")


__all__ = [
    "GRID_MAX_CELLS",
    "ExperimentError",
    "add_parser",
    "check_bound",
    "checked_config",
    "confirmed",
    "copy_small_files",
    "experiment_from_document",
    "fetch_warnings",
    "json_text",
    "load_experiment",
    "model_run_argv",
    "parse_bindings",
    "run_provenance",
    "run_record",
    "small_files",
]
