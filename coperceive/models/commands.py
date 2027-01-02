# SPDX-License-Identifier: Apache-2.0
"""``coperceive model list|inspect|check|run|train|checkpoints|curve|package|clone`` and
``model cache prune`` (spec §CLI)."""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import traceback
from collections.abc import Callable, Generator, Mapping, Sequence
from pathlib import Path
from typing import cast

import yaml

from coperceive.adapters.ingest import outdated_warnings
from coperceive.adapters.paths import PathError, Template
from coperceive.evaluation.commands import (
    EVAL_USER_ERRORS,
    print_kept,
    print_preset,
    print_scoring,
)
from coperceive.evaluation.config import ConfigError
from coperceive.evaluation.predictions import PredictionError
from coperceive.evaluation.scoring import resolve_scoring, score_run
from coperceive.model import Scene
from coperceive.models import overrides as config_overrides
from coperceive.models.batch import (
    EXIT_EVAL,
    EXIT_OK,
    BatchError,
    BatchReport,
    RunOptions,
    check_job_run,
    resolve_checkpoint_option,
    run_batch,
    utc_now,
)
from coperceive.models.cache import CacheError, prune
from coperceive.models.capture import DEFAULT_MAX_BYTES
from coperceive.models.check import check_plugin, render_check
from coperceive.models.codebase import (
    CLONE_SECONDS,
    RECORD_SUFFIX,
    CodeError,
    plan_build,
    plan_clone,
    registered_python,
)
from coperceive.models.curve import (
    CURVE_FILE,
    CurveError,
    best_checkpoint,
    list_checkpoints,
    read_curve,
)
from coperceive.models.curve_view import (
    DEFAULT_POINTS,
    MAX_POINTS,
    MIN_POINTS,
    curve_view,
    view_lines,
)
from coperceive.models.faults import FaultRefused, check_fault_target
from coperceive.models.inputs import InputError
from coperceive.models.overrides import Diff, OverridesError
from coperceive.models.package import PackageError, package_checkpoint, validation_values
from coperceive.models.registry import (
    PluginInfo,
    RegistryError,
    list_plugins,
    read_plugin,
    resolve_manifest,
)
from coperceive.models.runner import (
    PLUGIN_PYTHON_FLAG,
    check_plugin_python,
    child_environment,
    plugin_interpreter,
)
from coperceive.models.slurm import (
    ArrayJob,
    PlanFiles,
    SlurmError,
    SlurmPlan,
    plan_sbatch,
    plan_scenes,
    submit,
    validate_constraint,
    validate_gres,
    validate_partition,
    write_plan_files,
)
from coperceive.models.spec import (
    CONFIG_OVERRIDES,
    Manifest,
    ModelSpec,
    ModelSpecError,
    check_options,
    code_folder,
    manifest_sha256,
    render_argv,
    select_model,
)
from coperceive.models.train import (
    EXIT_CHILD,
    EXIT_STOPPED,
    LOG_FILE,
    TrainError,
    TrainReport,
    TrainRequest,
    check_request,
    check_run_folder,
    noted_stops,
    plan_train_sbatch,
    run_training,
    write_train_plan,
)
from coperceive.robustness.apply import export_perturbed_inputs
from coperceive.robustness.repair import BEV_GRID_SEARCH, REPAIR_FILE, RepairSelection
from coperceive.robustness.spec import PerturbationError, load_perturbation
from coperceive.store import read_scene
from coperceive.viewdata import scene_directories

_RUN_ID = re.compile(r"^[A-Za-z0-9._-]+$")


def _check_run_id(value: str) -> str:
    if value in {"", ".", ".."} or _RUN_ID.fullmatch(value) is None:
        raise BatchError("The run id may contain only letters, digits, '.', '_' and '-'.")
    return value


_USER_ERRORS = (
    ModelSpecError,
    RegistryError,
    BatchError,
    FaultRefused,
    PredictionError,
    PerturbationError,
    InputError,
    CacheError,
    SlurmError,
    TrainError,
    CurveError,
    PackageError,
    PathError,
    CodeError,
    OverridesError,
    OSError,
)

# The clone command's own limit: four git steps of at most CLONE_SECONDS each, plus the checks.
CLONE_LIMIT = 4 * CLONE_SECONDS + 60
# The build command's own limit: the copy and the repository's own build, plus the checks.
BUILD_LIMIT = 1800


def _add_plugin_python(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        PLUGIN_PYTHON_FLAG,
        dest="plugin_python",
        default=None,
        metavar="PATH",
        help="The plugin's interpreter (full path to its python) instead of the manifest's "
        "environment; checked before anything runs, passed to a Slurm job as given.",
    )


def add_repair_arguments(parser: argparse.ArgumentParser) -> None:
    """``--repair NAME`` and ``--repair-option K=V``, shared by ``model run`` and sweeps."""
    parser.add_argument(
        "--repair",
        default=None,
        metavar="NAME",
        help=(
            "Correct the faulted poses with a repair method before the model sees them; a "
            f"run without a fault spec refuses it. Built in: {BEV_GRID_SEARCH} (Coperceive's "
            "own LiDAR grid search). A method from an installed package runs inside "
            "coperceive: name only one you trust. Diagnostics go to "
            "perturbed/<scene>/repair.json in the run."
        ),
    )
    parser.add_argument(
        "--repair-option",
        action="append",
        default=[],
        metavar="K=V",
        help="An option of the repair method; repeatable. Needs --repair.",
    )


def repair_selection(args: argparse.Namespace) -> RepairSelection | None:
    """The ``--repair`` arguments, or None. Option values are checked by the method."""
    values = [str(item) for item in cast(list[object], args.repair_option)]
    if not isinstance(args.repair, str):
        if values:
            raise BatchError(
                "--repair-option needs --repair NAME: name the method the option is for, or "
                "leave the option out"
            )
        return None
    options: dict[str, str] = {}
    for item in values:
        key, sep, value = item.partition("=")
        if not sep or not key:
            raise BatchError(
                f"--repair-option expects K=V, got {item!r}; write it as a name and a value, "
                "for example --repair-option cell_m=0.5"
            )
        options[key] = value
    return RepairSelection(args.repair, tuple(options.items()))


def add_parser(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:  # type: ignore[type-arg]
    model = sub.add_parser("model", help="Model plugins: list, inspect, check, run (ADR 0011).")
    commands = model.add_subparsers(dest="model_command", required=True)

    listing = commands.add_parser(
        "list",
        help="Installed model plugins and the models each one registers.",
        description=(
            "One line per installed plugin (name, source, location) and, indented under "
            "it, one line per model: its key and, when the manifest gives the model a zoo "
            "block, the dataset it was trained on, its fusion kind, method, modalities and "
            "title. Pass a model key to 'model run' with --model."
        ),
    )
    listing.add_argument(
        "--json",
        action="store_true",
        help=(
            "Machine-readable listing: each plugin's manifest as a resolved path, its "
            "modules, and per model whether it needs a GPU, which --option keys it takes "
            "and, when the manifest states them, its zoo facts (dataset, fusion, method, "
            "modalities, noise)."
        ),
    )
    listing.set_defaults(func=list_command)

    inspect = commands.add_parser("inspect", help="Print the validated manifest and interpreter.")
    _add_plugin_python(inspect)
    _plugin_arguments(inspect)
    inspect.set_defaults(func=inspect_command)

    check = commands.add_parser("check", help="Run the conformance rules over a synthetic scene.")
    _plugin_arguments(check)
    check.add_argument("--model", default=None, help="One model; default every model.")
    check.add_argument("--keep", action="store_true", help="Keep the work directory.")
    check.add_argument("--work", default=None, help="Work root; default a temporary directory.")
    check.add_argument("--raw-root", default=None, help="Raw release for models with raw inputs.")
    check.add_argument("--option", action="append", default=[], metavar="K=V")
    _add_plugin_python(check)
    check.set_defaults(func=check_command)

    overrides = commands.add_parser(
        "overrides",
        help="Check config overrides against a checkpoint's own config; print the diff.",
        description=(
            "Asks the plugin to read the checkpoint's own config (no model is built and no "
            "weights are read) and to check the overrides in --option config_overrides=JSON: "
            "each key must exist there, the value must be of the base value's kind, and "
            "keys that name code are refused. Prints each value of the base config beside "
            "its override. 'experiment plan' and 'experiment submit' run the same check."
        ),
    )
    _plugin_arguments(overrides)
    overrides.add_argument("--model", default=None, help="The model key, as for model run.")
    overrides.add_argument(
        "--option",
        action="append",
        default=[],
        metavar="K=V",
        help="The model's options as for model run: its checkpoint and config_overrides.",
    )
    overrides.add_argument("--json", action="store_true", help="Print the diff as JSON.")
    _add_plugin_python(overrides)
    overrides.set_defaults(func=overrides_command, no_recorded_python=False)

    run = commands.add_parser("run", help="Run a model over scenes; write a predictions run.")
    _plugin_arguments(run)
    run.add_argument("--scenes", required=True, help="Directory of schema 1 scenes.")
    run.add_argument("--out", required=True, help="Predictions root.")
    run.add_argument("--run-id", required=True)
    run.add_argument("--model", default=None)
    run.add_argument(
        "--agents",
        default=None,
        help=(
            "Comma-separated agent ids; default: every agent of a type the model takes. "
            "Recorded in run.json: a run id whose scenes were written with other agents is "
            "refused without --force, and with --slurm always."
        ),
    )
    run.add_argument(
        "--source",
        default=None,
        help=(
            "One of the sources the manifest lists for the model; default: the first. Recorded "
            "in run.json and checked for a run id that has scenes, like --agents."
        ),
    )
    run.add_argument("--scene-ids", default=None, help="Comma-separated scene ids.")
    run.add_argument("--raw-root", default=None)
    run.add_argument("--media-root", action="append", default=[])
    run.add_argument("--artifacts", default=None, help="An earlier run's cache for depends_on.")
    run.add_argument("--no-auto-dependencies", action="store_true")
    run.add_argument("--option", action="append", default=[], metavar="K=V")
    run.add_argument(
        "--protocol",
        choices=("default", "legacy"),
        default=None,
        help=(
            "Evaluation protocol to record for this run (run.json provenance); a later "
            "eval run without --protocol or a config protocol uses it. default: per-frame "
            "ranking, connected-union ground truth (70 m). legacy: the v0.1.1 rules."
        ),
    )
    run.add_argument(
        "--evaluate",
        action="store_true",
        help=(
            "After the run (complete or partial), score it as 'eval run <run-id>' would and "
            "write metrics.json and evaluation.json. With --slurm, inside the same job. "
            "Exit 5: the run completed but scoring failed; a model failure keeps its code."
        ),
    )
    run.add_argument(
        "--eval-config",
        default=None,
        metavar="PATH",
        help="Evaluation config YAML for --evaluate (as eval run --config). Default: the spec.",
    )
    run.add_argument(
        "--eval-preset",
        default=None,
        metavar="ID",
        help=(
            "Built-in evaluation preset for --evaluate (as eval run --preset): a named, "
            "locked rule set recorded with the result. `coperceive eval presets list` prints "
            "the ids. Refused without --evaluate, and with a --protocol or --eval-config "
            "that says something else. With --slurm the job's scoring step gets --preset ID."
        ),
    )
    _add_plugin_python(run)
    # Written into a Slurm job's model run line when the plan took no interpreter from a
    # clone's record: the job then runs the interpreter its job spec names.
    run.add_argument("--no-recorded-python", action="store_true", help=argparse.SUPPRESS)
    run.add_argument("--frame-timeout", type=float, default=None)
    run.add_argument("--run-timeout", type=float, default=None)
    run.add_argument("--no-cache", action="store_true")
    run.add_argument("--hash-inputs", action="store_true")
    run.add_argument("--work", default=None)
    run.add_argument(
        "--force",
        action="store_true",
        help=(
            "Write the selected scenes again. A scene comes from the run's cache when it was "
            "computed with the same checkpoint, manifest, options, agents, source, faults and "
            "repair, from the scene as it is now; add --no-cache to run the model for every "
            "scene. Needed for a run id whose scenes were written with other settings or were "
            "prepared again since; with --slurm that is always refused."
        ),
    )
    run.add_argument(
        "--perturb",
        default=None,
        help=(
            "Perturbation spec, for example latency_frames=2,pose_noise_xy=0.2,seed=7, or one "
            "JSON object (needed for per-agent faults; see the Perturbations page of the docs). "
            "Refused for a model whose manifest says that it reads nothing from the frames."
        ),
    )
    add_repair_arguments(run)
    run.add_argument(
        "--capture-features",
        action="store_true",
        help=(
            "Also save feature maps: per frame, one reduced bird's-eye-view map per agent "
            "before fusion and one of the fused features, and for models whose fusion has "
            "one, each agent's share in the fusion, under <run>/<scene>/features/. "
            "Off by default; only for a plugin and model that support it (OpenCOOD "
            "intermediate fusion). The run's boxes do not change, and the result cache is "
            "not read. With --slurm the job's run line gets the option, and the maps come "
            "home with the run."
        ),
    )
    run.add_argument(
        "--capture-max-bytes",
        type=int,
        default=None,
        metavar="BYTES",
        help=(
            "With --capture-features: the most bytes of feature files this run may store "
            f"(default {DEFAULT_MAX_BYTES}, 256 MiB). When it is reached capture stops at a "
            "frame boundary, the run goes on, and run.json says the capture is partial."
        ),
    )
    run.add_argument(
        "--staging-seconds",
        type=float,
        default=None,
        help="The rsync wall time the Slurm job measured; recorded as timings.staging_s.",
    )
    run.add_argument(
        "--slurm",
        action="store_true",
        help=(
            "Emit the sbatch for this run under <out>/.slurm/ and print it; run nothing. A "
            "job spec (<run_id>.job.json) is written beside it when every value of the job "
            "fits the capsule format; otherwise one line says which value does not and what "
            "to change."
        ),
    )
    run.add_argument("--submit", action="store_true", help="With --slurm: also sbatch it.")
    run.add_argument(
        "--slurm-python", default=None, help="Interpreter on the node; default this one."
    )
    run.add_argument(
        "--slurm-partition",
        default=None,
        help="Slurm partition for --slurm; defaults to $COPERCEIVE_SLURM_PARTITION.",
    )
    run.add_argument(
        "--slurm-gres",
        default=None,
        help=(
            "GPU request for --slurm, written as #SBATCH --gres: gpu:<count> or "
            "gpu:<type>:<count>, for example gpu:typea:1. Defaults to $COPERCEIVE_SLURM_GRES, "
            "then to gpu:1 when the model's manifest says gpu: true."
        ),
    )
    run.add_argument(
        "--slurm-constraint",
        default=None,
        help=(
            "Node features for --slurm, written as #SBATCH --constraint: feature names joined "
            "by '&' (all) or by '|' (any), for example 'feata|featb'. Defaults to "
            "$COPERCEIVE_SLURM_CONSTRAINT, then to the manifest's resources.slurm_constraint."
        ),
    )
    run.add_argument("--slurm-logs", default=None, help="Slurm log directory; default ~/logs.")
    run.add_argument(
        "--slurm-results", default=None, help="Per-job results root; default ~/results."
    )
    run.add_argument(
        "--slurm-scratch-template",
        default=None,
        help=(
            "Scratch template from the cluster profile for the job's temporary work "
            "(default: $COPERCEIVE_SLURM_SCRATCH_TEMPLATE; required, for example "
            "/scratch/$USER/$SLURM_JOB_ID)."
        ),
    )
    run.set_defaults(func=run_command)
    _add_train_parsers(commands.add_parser)

    perturb = commands.add_parser(
        "perturb-inputs",
        help="Write perturbed poses and the unchanged ground truth for an external script.",
    )
    perturb.add_argument("--scenes", required=True, help="Directory of schema 1 scenes.")
    perturb.add_argument("--scene", required=True, help="Scene id.")
    perturb.add_argument(
        "--perturb",
        required=True,
        help=(
            "Perturbation spec: key=value pairs, or one JSON object (needed for per-agent "
            "faults; see the Perturbations page of the docs)."
        ),
    )
    perturb.add_argument(
        "--out", required=True, help="Directory for perturbation.json and frames.json."
    )
    perturb.add_argument("--ego", default=None, help="Ego agent id. Default: the first agent.")
    perturb.set_defaults(func=perturb_command)

    clone = commands.add_parser(
        "clone",
        help="Register a model codebase by https address and full commit; print its clone command.",
        description=(
            "Checks the registration, then prints the exact command that clones that commit "
            "into <results-root>/coperceive-models/<host>/<owner>/<repository>/<commit> and the "
            "experiment's model.code record. Nothing runs without --run. The command runs only "
            "git, mkdir, find, id and, where it exists, timeout, and no code from the "
            "repository. git gets no prompts, no hooks, no submodules, no LFS download, https "
            "only; the command then refuses a clone that another account could change, whose "
            "HEAD is not the commit or whose files changed. Running a model from the clone "
            "later runs that repository's code under your own account."
        ),
    )
    clone.add_argument(
        "--url",
        required=True,
        help="The repository's https address on github.com, without a user name or a token.",
    )
    clone.add_argument(
        "--commit",
        required=True,
        help="The full 40-character commit id in lowercase hexadecimal; never a branch or tag.",
    )
    clone.add_argument(
        "--package",
        required=True,
        help="The top-level Python package to import from the repository, for example opencood.",
    )
    clone.add_argument(
        "--python",
        default=None,
        metavar="PATH",
        help=(
            "Interpreter to run the model with (full path on the cluster). With --run it is "
            "recorded beside the clone (<folder>.python); a model run from that folder that "
            "gives no --plugin-python takes it from there."
        ),
    )
    clone.add_argument(
        "--results-root",
        required=True,
        metavar="DIR",
        help="The cluster profile's results folder (full path); the clone goes under it.",
    )
    clone.add_argument(
        "--run",
        action="store_true",
        help=f"Run the printed command here and now (each git step at most {CLONE_SECONDS} s).",
    )
    clone.set_defaults(func=clone_command)

    build = commands.add_parser(
        "build",
        help="Build a clone's compiled extensions in a folder beside it; print the command first.",
        description=(
            "Checks the clone folder that coperceive model clone printed, then prints the exact "
            "command that builds the repository's compiled extensions without writing into the "
            "clone: it checks the clone as the clone command does, copies its files into "
            "<folder>.build/src, runs '<python> <setup> build_ext --inplace' there and checks "
            "the clone again. Nothing runs without --run. Building runs the repository's setup "
            "script, so it runs that repository's code under your own account. A run takes the "
            "built modules with --option code_build=true."
        ),
    )
    build.add_argument(
        "--code-dir",
        required=True,
        metavar="DIR",
        help="The clone folder that coperceive model clone printed.",
    )
    build.add_argument(
        "--setup",
        required=True,
        metavar="PATH",
        help=(
            "The repository's setup script, relative to the clone's top folder, for example "
            "<package>/utils/setup.py."
        ),
    )
    build.add_argument(
        "--python",
        default=None,
        metavar="PATH",
        help=(
            "Interpreter to build with (full path), the one the model runs with. Default: the "
            "interpreter recorded beside the clone by coperceive model clone --python."
        ),
    )
    build.add_argument(
        "--run",
        action="store_true",
        help=f"Run the printed command here and now (at most {BUILD_LIMIT} s in all).",
    )
    build.set_defaults(func=build_command)

    cache = commands.add_parser("cache", help="The per-scene result cache of runs.")
    cache_commands = cache.add_subparsers(dest="cache_command", required=True)
    prune_parser = cache_commands.add_parser("prune", help="Delete cache directories.")
    prune_parser.add_argument("--out", required=True)
    prune_parser.add_argument("--run-id", default=None)
    prune_parser.add_argument("--plugin", default=None)
    prune_parser.add_argument("--model", default=None)
    prune_parser.set_defaults(func=prune_command)


def _add_train_parsers(new_parser: Callable[..., argparse.ArgumentParser]) -> None:
    train = new_parser(
        "train",
        help="Train a model through a plugin that declares training; keep its log and curves.",
        description=(
            "Start the training entry of a plugin whose manifest has a train block, in the "
            "plugin's interpreter. The run folder <out>/<run-id> gets the training's own "
            "log (train.log), the curve file (curves.jsonl: one JSON object per training "
            "step and per validated epoch), the coperceive version and commit that trained "
            "(coperceive-code.json) and the checkpoints. With --slurm the job script "
            "is written and printed instead and nothing runs; --submit also submits it. "
            "Resume is the same command with --resume-from."
        ),
    )
    _plugin_arguments(train)
    train.add_argument("--model", default=None, help="The model key; needed with several.")
    train.add_argument("--config", metavar="FILE", help="Your training config; never changed.")
    train.add_argument("--out", required=True, help="Folder that holds training runs.")
    train.add_argument("--run-id", required=True, help="Names the run folder <out>/<run-id>.")
    train.add_argument("--train-root", metavar="DIR", help="Training data folder.")
    train.add_argument("--validate-root", metavar="DIR", help="Validation data folder.")
    train.add_argument(
        "--epochs", type=int, metavar="N", help="Stop after N epochs, finished ones included."
    )
    train.add_argument("--seed", type=int, metavar="N", help="Seed for the random generators.")
    train.add_argument(
        "--override",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help=(
            "Change one number or boolean of the config, for example "
            "train_params.batch_size=4. Only sections the plugin's train block lists; the "
            "key must exist in the config and keep its kind. Repeatable."
        ),
    )
    train.add_argument("--option", action="append", default=[], metavar="K=V")
    train.add_argument(
        "--resume-from",
        metavar="CHECKPOINT",
        help=(
            "Continue from this checkpoint file ('model checkpoints' lists them); the rest of "
            "the command stays the same. Pass a larger --epochs to train further."
        ),
    )
    _add_plugin_python(train)
    train.add_argument(
        "--slurm",
        action="store_true",
        help="Write the job script <out>/.slurm/<run-id>.train.sbatch and print it; run nothing.",
    )
    train.add_argument("--submit", action="store_true", help="With --slurm: also sbatch it.")
    train.add_argument(
        "--slurm-time",
        metavar="HH:MM:SS",
        help=(
            "The job's time limit (also D-HH:MM:SS). Required with --slurm: training has no "
            "estimate, so the limit is yours to give."
        ),
    )
    train.add_argument(
        "--stage-data",
        action="store_true",
        help="With --slurm: copy both data folders into the job's scratch and train from there.",
    )
    train.add_argument("--slurm-python", help="Interpreter on the node; default this one.")
    train.add_argument(
        "--slurm-partition", help="Slurm partition; defaults to $COPERCEIVE_SLURM_PARTITION."
    )
    same = "as for 'model run' in Slurm mode, with the same environment variable."
    train.add_argument("--slurm-gres", help=f"GPU request for the job, {same}")
    train.add_argument("--slurm-constraint", help=f"Node features for the job, {same}")
    train.add_argument("--slurm-logs", help="Slurm log directory; default ~/logs.")
    train.add_argument("--slurm-scratch-template", help=f"Scratch template (required), {same}")
    train.set_defaults(func=train_command)

    checkpoints = new_parser(
        "checkpoints",
        help="List a training run's checkpoints and name the best one.",
        description=(
            "The checkpoint files of the run folder <out>/<run-id> with epoch, size and "
            "time, and the best one: the checkpoint whose epoch has the best validation "
            "value in the run's curve file (of equal values the earliest). Without a "
            "validation value for any listed checkpoint none is called best, and the reason "
            "is printed."
        ),
    )
    _plugin_arguments(checkpoints)
    checkpoints.add_argument("--out", required=True, help="Folder that holds training runs.")
    checkpoints.add_argument("--run-id", required=True, help="The run id given to model train.")
    checkpoints.add_argument("--json", action="store_true", help="One JSON document; no paths.")
    checkpoints.set_defaults(func=checkpoints_command)

    curve = new_parser(
        "curve",
        help="Show the loss and validation values of a training run, also while it runs.",
        description=(
            "Reads the curve file of the run folder <out>/<run-id> once and prints its "
            "training values per step and its validation values per epoch. A long training is "
            "thinned: the steps are cut into equal parts and each part keeps its lowest and "
            "highest value; the first, the last and the best validation point always stay, "
            "a value that is not a finite number keeps a place between the points around it, "
            "and nothing is averaged. A last line that is still being written is left out. "
            "Reads only; needs no GPU."
        ),
    )
    _plugin_arguments(curve)
    curve.add_argument("--out", required=True, help="Folder that holds training runs.")
    curve.add_argument("--run-id", required=True, help="The run id given to model train.")
    curve.add_argument(
        "--points",
        type=int,
        default=DEFAULT_POINTS,
        metavar="N",
        help=f"At most N training points and N validation points, {MIN_POINTS} to {MAX_POINTS} "
        f"(default {DEFAULT_POINTS}).",
    )
    curve.add_argument("--json", action="store_true", help="One JSON document; no paths.")
    curve.set_defaults(func=curve_command)

    package = new_parser(
        "package",
        help="Package one checkpoint of a training run as the archive model run loads.",
        description=(
            "Writes <to>/<run-id>-<checkpoint>.zip, the file model run and experiment plan "
            "take as the model's checkpoint: the checkpoint and the run folder's files the "
            "plugin's train block names for it, nothing else. Without --checkpoint the best "
            "checkpoint is packaged, as model checkpoints names it. Beside it, "
            "<run-id>-<checkpoint>.provenance.json says what was packaged from which run, "
            "without a path. A checkpoint that is missing or not whole is refused, and no "
            "file is written over. The checkpoint is read and copied on this machine: for one "
            "of many gigabytes, run the command in a job."
        ),
    )
    _plugin_arguments(package)
    package.add_argument("--out", required=True, help="Folder that holds training runs.")
    package.add_argument("--run-id", required=True, help="The run id given to model train.")
    package.add_argument(
        "--checkpoint",
        metavar="FILE_NAME",
        help="The checkpoint to package, by its file name ('model checkpoints' lists them); "
        "default the best one.",
    )
    package.add_argument(
        "--to",
        required=True,
        metavar="DIR",
        help="Folder for the archive and its provenance file (a leading ~ is expanded).",
    )
    package.add_argument(
        "--reuse",
        action="store_true",
        help="When the archive is already there and holds exactly this checkpoint, use it "
        "instead of refusing; any other file is still refused.",
    )
    package.set_defaults(func=package_command)


def _plugin_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("plugin", nargs="?", default=None, help="Plugin name (entry point).")
    parser.add_argument("--manifest", default=None, help="Manifest file instead of a name.")


def _guarded(action: Callable[[argparse.Namespace], None], args: argparse.Namespace) -> None:
    try:
        action(args)
    except _USER_ERRORS as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1) from None


def _manifest(args: argparse.Namespace) -> Manifest:
    manifest = Path(args.manifest) if args.manifest else None
    return resolve_manifest(args.plugin, manifest=manifest)


def _options(values: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in values:
        key, sep, value = item.partition("=")
        if not sep or not key:
            raise ModelSpecError(f"--option expects K=V, got {item!r}")
        out[key] = value
    return out


def _csv(value: str | None) -> tuple[str, ...] | None:
    if value is None:
        return None
    return tuple(part for part in value.split(",") if part)


# -- commands ----------------------------------------------------------------------------------


LIST_FORMAT = "coperceive-model-list"
LIST_FORMAT_VERSION = 1


def list_command(args: argparse.Namespace) -> None:
    rows = list_plugins()
    # Importing a plugin runs its code: whatever it prints (through Python or straight to
    # file descriptor 1) goes to stderr, so stdout holds only the listing.
    with _stdout_to_stderr():
        plugins = [(row, read_plugin(row)) for row in rows]
    if getattr(args, "json", False):
        payload = {
            "format": LIST_FORMAT,
            "format_version": LIST_FORMAT_VERSION,
            "plugins": [_plugin_json(row, found) for row, found in plugins],
        }
        print(json.dumps(payload, indent=2, sort_keys=True))
        return
    width = max((len(row.name) for row in rows), default=4)
    for row, found in plugins:
        print(f"{row.name.ljust(width)}  {row.source.ljust(11)}  {row.location}")
        if isinstance(found, str):
            print(f"  manifest not read: {' '.join(found.split())}")
        else:
            for line in _model_lines(found[1]):
                print(line)
    if not rows:
        print("no model plugins installed (entry point group coperceive.models)")


def _model_lines(manifest: Manifest) -> list[str]:
    """The plain listing's lines for one plugin's models, in manifest order: the key and,
    for a model with a zoo block, dataset, fusion, method, modalities and title, in columns
    as wide as the plugin's widest value."""
    rows: list[tuple[str, ...]] = []
    for key, spec in manifest.models.items():
        zoo = spec.zoo
        if zoo is None:
            rows.append((key,))
        else:
            modalities = ",".join(spec.inputs.modalities)
            rows.append((key, zoo.dataset, zoo.fusion, zoo.method, modalities, zoo.title))
    widths = [max((len(row[i]) for row in rows if len(row) > i), default=0) for i in range(5)]
    lines: list[str] = []
    for row in rows:
        # Every cell but the last is padded, so a row never ends in spaces.
        padded = [cell.ljust(widths[i]) for i, cell in enumerate(row[:-1])]
        lines.append("  " + "  ".join([*padded, row[-1]]))
    return lines


def _plugin_json(row: PluginInfo, found: tuple[Path, Manifest] | str) -> dict[str, object]:
    """One plugin of ``model list --json``. A plugin whose manifest cannot be resolved or
    read is listed with ``manifest: null`` and the reason."""
    entry: dict[str, object] = {
        "name": row.name,
        "source": row.source,
        "location": row.location,
        "manifest": None,
        "error": None,
        "modules": [],
        "models": {},
    }
    if isinstance(found, str):
        entry["error"] = found
        return entry
    path, manifest = found
    entry["manifest"] = str(path.resolve())
    entry["modules"] = list(manifest.environment.modules)
    entry["models"] = {key: _model_json(spec) for key, spec in manifest.models.items()}
    return entry


def _model_json(spec: ModelSpec) -> dict[str, object]:
    """One model of ``model list --json``. ``zoo`` is present only when the manifest gives
    the model a zoo block, so a reader treats a missing key as "not stated"."""
    model: dict[str, object] = {
        "gpu": spec.resources.gpu,
        "options": sorted(spec.options),
        # The option that names the checkpoint file; null when the manifest declares none.
        "checkpoint_option": None if spec.checkpoint is None else spec.checkpoint.option,
        "cpus": spec.resources.cpus,
        "memory_gb": spec.resources.memory_gb,
        "transient_artifacts": list(spec.outputs.transient_artifacts),
        "depends_on": sorted({dependency.model for dependency in spec.depends_on}),
        # plan_sbatch writes it as #SBATCH --constraint (the Griffin GPU pin).
        "slurm_constraint": spec.resources.slurm_constraint,
        # plan_sbatch's --time estimate (time_limit) from the manifest's resources.
        "seconds_per_sample": spec.resources.seconds_per_sample,
        "staging_seconds": spec.resources.staging_seconds,
        "conversion_seconds": spec.resources.conversion_seconds,
        # True when inputs.raw is non-empty: the model reads files under --raw-root.
        # An empty list (the OpenCOOD models, the fake plugin) does not.
        "raw_inputs": bool(spec.inputs.raw),
    }
    if spec.zoo is not None:
        noise = spec.zoo.trained_with_noise
        model["zoo"] = {
            "title": spec.zoo.title,
            "dataset": spec.zoo.dataset,
            "fusion": spec.zoo.fusion,
            "method": spec.zoo.method,
            # From inputs.modalities, repeated here so a chooser reads one object.
            "modalities": list(spec.inputs.modalities),
            "eval_noise": spec.zoo.eval_noise,
            "trained_with_noise": dict(noise) if noise is not None else None,
        }
    return model


@contextlib.contextmanager
def _stdout_to_stderr() -> Generator[None, None, None]:
    """Send stdout to stderr for the block, at the Python level and at file descriptor 1."""
    sys.stdout.flush()
    try:
        saved = os.dup(1)
    except OSError:
        saved = None
    try:
        if saved is not None:
            os.dup2(2, 1)
        with contextlib.redirect_stdout(sys.stderr):
            yield
    finally:
        sys.stderr.flush()
        if saved is not None:
            os.dup2(saved, 1)
            os.close(saved)


def inspect_command(args: argparse.Namespace) -> None:
    _guarded(_inspect, args)


def _inspect(args: argparse.Namespace) -> None:
    manifest = _manifest(args)
    payload = _as_plain(manifest)
    print(yaml.safe_dump(payload, sort_keys=False), end="")
    assert manifest.source is not None
    override = Path(args.plugin_python) if args.plugin_python else None
    try:
        interpreter, source = plugin_interpreter(
            manifest.environment, plugin_dir=manifest.source.parent, override=override
        )
        print(f"interpreter_source: {source}")
        print(f"interpreter: {interpreter}")
    except ModelSpecError as exc:
        print(f"interpreter: unresolved ({exc})")
        if override is not None:
            raise SystemExit(1) from None


def _as_plain(value: object) -> object:
    if isinstance(value, dict):
        return {str(k): _as_plain(v) for k, v in value.items()}  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
    if isinstance(value, (list, tuple)):
        return [_as_plain(v) for v in value]  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (set, frozenset)):
        items = cast(set[object], value)  # pyright: ignore[reportUnknownArgumentType]
        return sorted((_as_plain(v) for v in items), key=str)
    if isinstance(value, Template):  # before the dataclass branch: a Template is one
        return value.text
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        # Field by field, not asdict(): asdict would turn a nested Template into a dict
        # with its frozenset before this function could replace it by its text.
        return {f.name: _as_plain(getattr(value, f.name)) for f in dataclasses.fields(value)}
    return value


def check_command(args: argparse.Namespace) -> None:
    _guarded(_check, args)


def _check(args: argparse.Namespace) -> None:
    import tempfile

    manifest = _manifest(args)
    if args.model is not None:
        select_model(manifest, args.model)
    work_root = Path(args.work) if args.work else Path(tempfile.mkdtemp(prefix="coperceive-check-"))
    results = check_plugin(
        manifest,
        model=args.model,
        work_root=work_root,
        keep=bool(args.keep),
        raw_root=Path(args.raw_root) if args.raw_root else None,
        parent_env=dict(os.environ),
        options=_options(list(args.option)) or None,
        plugin_python=_plugin_python(args),
    )
    print(render_check(manifest.name, results), end="")
    if args.keep:
        print(f"kept {work_root}")
    if any(result.status == "fail" for result in results):
        raise SystemExit(1)


def overrides_command(args: argparse.Namespace) -> None:
    _guarded(_overrides, args)


def _overrides(args: argparse.Namespace) -> None:
    manifest = _manifest(args)
    spec = select_model(manifest, args.model)
    effective = check_options(spec, _options(list(args.option)))
    _registered_interpreter(args, manifest)  # a clone's own interpreter, as model run takes it
    diff = config_diff(manifest, spec, effective, _plugin_python(args))
    if args.json:
        print(json.dumps(config_overrides.diff_json(diff), indent=2, sort_keys=True))
    else:
        print("\n".join(config_overrides.diff_lines(diff)))


def config_diff(
    manifest: Manifest,
    spec: ModelSpec,
    effective: Mapping[str, object],
    plugin_python: Path | None,
) -> Diff:
    """The plugin's check of ``effective``'s config overrides against the checkpoint's own
    config (spec §Config overrides), run once on this machine; refused overrides, or a
    model that takes none, are an ``OverridesError``. The checkpoint path is made absolute
    first, as ``model run`` does, because the check runs in a temporary directory."""
    if CONFIG_OVERRIDES not in spec.options:
        raise OverridesError(
            f"Model {spec.key} of plugin {manifest.name} takes no config overrides: its "
            f"manifest declares no {CONFIG_OVERRIDES} option."
        )
    if manifest.source is None:
        raise OverridesError(
            f"The manifest of plugin {manifest.name} was not read from a file, so its plugin "
            "folder is unknown and the overrides cannot be checked. Pass the plugin by name "
            "or with --manifest FILE."
        )
    options = dict(effective)
    resolve_checkpoint_option(spec, options)
    overrides = config_overrides.parse(str(options.get(CONFIG_OVERRIDES) or ""))
    plugin_dir = manifest.source.parent
    python, _source = plugin_interpreter(
        manifest.environment, plugin_dir=plugin_dir, override=plugin_python
    )
    with tempfile.TemporaryDirectory(prefix="coperceive-overrides-") as work:
        argv = render_argv(
            manifest,
            CONFIG_OVERRIDES,
            python=python,
            plugin_dir=plugin_dir,
            work_dir=Path(work),
            model=spec.key,
            options=options,
        )
        env = child_environment(
            manifest, plugin_dir=plugin_dir, work_dir=Path(work), parent=os.environ
        )
        return config_overrides.run_check(
            argv, env=env, cwd=work, options=options, overrides=overrides
        )


def run_command(args: argparse.Namespace) -> None:
    _guarded(_run, args)


def _run(args: argparse.Namespace) -> None:
    manifest, options = prepare_run(args)
    out = Path(args.out)
    for warning in outdated_warnings(_selected_folders(Path(args.scenes), options.scene_ids)):
        print(f"warning: {warning}", file=sys.stderr)
    if args.slurm:
        job = plan_slurm(args, manifest, options)
        print_planned(job)
        if args.submit:
            print(f"job {submit(job.files.script)}")
        return
    if args.submit:
        raise BatchError("--submit needs --slurm")
    with noted_stops() as asked:
        report = run_batch(
            manifest,
            Path(args.scenes),
            out,
            str(args.run_id),
            options,
            created_utc=utc_now(),
            stops=asked,
        )
        code = _end_run(args, report, options, out)
    if options.evaluate:
        if asked:
            print("The run was not scored, because it was asked to stop.", file=sys.stderr)
            scored = False
        else:
            scored = _evaluate(Path(args.scenes), out, str(args.run_id), options)
        code = combined_exit_code(code, scored)
    if code != 0:
        raise SystemExit(code)


def _end_run(args: argparse.Namespace, report: BatchReport, options: RunOptions, out: Path) -> int:
    """Print how the run ended; its exit code."""
    for unknown, what, flag in (
        (report.agents_unknown, "agents", "--agents"),
        (report.source_unknown, "source", "another --source"),
    ):
        if unknown:
            print(
                f"warning: run {args.run_id!r} does not record which {what} its finished scenes "
                "were made with: an earlier coperceive wrote it, or its scenes were made with "
                f"different --{what}. They are kept as they are. If they may have been made with "
                f"{flag}, run this command again with --force",
                file=sys.stderr,
            )
    _print_report(report, out, str(args.run_id))
    for scene_id in report.cache_outdated:
        print(
            f"scene {scene_id}: its cached boxes were not used: the scene was prepared again "
            "since, or they do not record the scene they were computed from"
        )
    if options.perturbation is not None:
        print(f"perturbation {options.perturbation.canonical()}")
    if options.repair is not None:
        where = f"{out / str(args.run_id)}/perturbed/<scene>/{REPAIR_FILE}"
        print(f"repair {options.repair.name}: corrections and pose errors in {where}")
        for scene_id in report.repair_missing:
            print(
                f"scene {scene_id}: no {REPAIR_FILE}: its boxes came from the cache and the "
                "diagnostics of this repair are not available; add --force --no-cache to "
                "compute them"
            )
    if report.features is not None:
        print(report.features)
    if report.weights_missing is not None:
        print(report.weights_missing)
    if report.transmitted is not None:
        print(report.transmitted)
    # A run that was stopped, or in which a scene failed, has scenes left to do.
    if report.status == "complete" and report.skipped and not (report.completed or options.force):
        print(
            f"run {args.run_id!r} already has every selected scene; use --force to redo it",
            file=sys.stderr,
        )
        raise SystemExit(1)
    code = report.exit_code
    if code != 0:
        print(f"run {report.status}: {report.reason}", file=sys.stderr)
    if report.stopped:
        kept = len(report.completed) + len(report.skipped)
        again = (
            "The same command runs every scene again, because of --force."
            if options.force
            else "Run the same command again, or submit the same job again, to run the others."
        )
        print(f"Finished scenes are kept: {kept}. {again}", file=sys.stderr)
    return code


def _selected_folders(root: Path, scene_ids: Sequence[str] | None) -> list[Path]:
    """The scene folders a run reads. A folder that is not there is the run's to report."""
    folders = scene_directories(root) if root.is_dir() else []
    return [path for path in folders if scene_ids is None or path.name in scene_ids]


def prepare_run(args: argparse.Namespace) -> tuple[Manifest, RunOptions]:
    """What ``model run`` checks before it runs or plans anything: the run id, the
    manifest, ``--plugin-python``, the options, the evaluation flags and whether a fault
    spec can reach the model."""
    args.run_id = _check_run_id(str(args.run_id))
    manifest = _manifest(args)
    _plugin_python(args)
    _registered_interpreter(args, manifest)
    options = _run_options(args)
    _check_evaluate(options)
    if options.perturbation is not None:
        # A fault that cannot reach the model is refused before a scene is read, a child
        # is started or a script is written; a manifest that does not say gets one warning.
        warning = check_fault_target(manifest, select_model(manifest, options.model))
        if warning is not None:
            print(f"warning: {warning}", file=sys.stderr)
    return manifest, options


def _registered_interpreter(args: argparse.Namespace, manifest: Manifest) -> None:
    """A run from a clone folder that gives no ``--plugin-python`` takes the interpreter
    recorded beside the clone (``coperceive model clone --python``), as if it were given.

    The record is read where the run is planned, never in the Slurm job: the job's model run
    line carries the interpreter it took (``--plugin-python``) or ``--no-recorded-python``.
    """
    if args.plugin_python or args.no_recorded_python:
        return
    spec = select_model(manifest, args.model)
    folder = code_folder(spec, _options(list(args.option)))
    if spec.code is None or not folder:
        return
    try:
        python = registered_python(folder)
    except CodeError as exc:
        raise BatchError(f"--option {spec.code.option}: {exc}") from None
    if python is None:
        return
    args.plugin_python = python
    _plugin_python(args)
    print(
        f"interpreter: {python}, recorded with the clone {folder} (give --plugin-python to "
        "use another)",
        file=sys.stderr,
    )


def run_arguments(argv: Sequence[str]) -> argparse.Namespace:
    """``argv`` parsed as the arguments of ``coperceive model run``, by that command's own
    parser, so a caller that builds such a command line gets exactly what it would."""
    parser = argparse.ArgumentParser(prog="coperceive")
    add_parser(parser.add_subparsers(dest="command", required=True))
    return parser.parse_args(["model", "run", *argv])


def _check_evaluate(options: RunOptions) -> None:
    """``--eval-config`` and ``--eval-preset`` need ``--evaluate``; the config, the preset
    id and their agreement with ``--protocol`` and with each other are checked now, so a bad
    one fails before the model runs or a job is written. The run's recorded protocol is
    ``--protocol`` itself, so nothing is missing."""
    if options.eval_config is not None and not options.evaluate:
        raise BatchError("--eval-config needs --evaluate")
    if options.eval_preset is not None and not options.evaluate:
        raise BatchError(
            "--eval-preset needs --evaluate: an evaluation preset applies only when the run "
            "is scored. Add --evaluate, or drop --eval-preset."
        )
    if not options.evaluate:
        return
    try:
        resolve_scoring(
            options.eval_config,
            options.eval_protocol,
            options.eval_preset,
            preset_flag="--eval-preset",
            config_flag="--eval-config",
        )
    except (ConfigError, OSError) as exc:
        raise BatchError(f"--evaluate: {exc}") from None


def _evaluate(scenes: Path, out: Path, run_id: str, options: RunOptions) -> bool:
    """Score the run as ``eval run --scenes <the run's scenes>`` does; True when every scene
    scored. Never raises a
    user error: a scoring failure is reported, recorded, and returned."""
    try:
        scoring = score_run(
            scenes,
            out,
            run_id,
            config_path=options.eval_config,
            protocol=options.eval_protocol,
            # The run's own selection, as the job's staged scenes are: eval run --scenes.
            scene_ids=options.scene_ids,
            created_utc=utc_now(),
            command="model run --evaluate",
            preset=options.eval_preset,
        )
    except EVAL_USER_ERRORS as exc:
        print(f"evaluate failed: {exc}", file=sys.stderr)
        print_kept(out, run_id)
        return False
    except Exception:
        # Not a user error: a bug. Print it, but keep the model's own exit code.
        print("evaluate failed:", file=sys.stderr)
        traceback.print_exc()
        print_kept(out, run_id)
        return False
    print_scoring(scoring.report)
    print_preset(scoring, run_id)
    if not scoring.ok:
        print_kept(out, run_id)
    return scoring.ok


def combined_exit_code(model_code: int, scored: bool) -> int:
    """``model run --evaluate``'s exit code (docs/spec/model-plugin.md, §Exit codes): the
    model's own non-zero code always wins; a complete run whose scoring failed is 5."""
    if model_code != EXIT_OK:
        return model_code
    return EXIT_OK if scored else EXIT_EVAL


@dataclasses.dataclass(frozen=True)
class PlannedJob:
    """A written ``model run --slurm`` plan: the plan, its files, the lines the command
    prints before the script, and the two folders the script names."""

    plan: SlurmPlan
    files: PlanFiles
    lines: tuple[str, ...]
    logs_dir: Path
    results_dir: Path


def print_planned(job: PlannedJob) -> None:
    for line in job.lines:
        print(line)
    print(job.plan.script, end="")


def plan_slurm(args: argparse.Namespace, manifest: Manifest, options: RunOptions) -> PlannedJob:
    """Plan and write the sbatch of ``model run --slurm``; submit nothing. A run folder whose
    finished scenes were made with other agents, another source, or other options, faults or
    repair, or from another preparation of a scene, is refused here, before anything is written,
    for every command that plans such a job (``check_job_run``)."""
    job = plan_job(args, manifest, options)
    plan = job.plan
    model = select_model(manifest, options.model)
    scenes, out = Path(args.scenes), Path(args.out)
    unrecorded = check_job_run(
        scenes,
        out,
        str(args.run_id),
        model,
        options,
        manifest_digest=manifest_sha256(manifest),
    )
    for what in unrecorded:
        says, flag = {
            "agents": ("none were named", "--agents"),
            "source": (f"it was {model.outputs.sources[0][0]!r}", "another --source"),
        }[what]
        # A forced job starts from an empty folder; any other one sees the record and keeps it.
        then = (
            f"the run.json of this job will say that {says}"
            if options.force
            else "this job keeps them as they are"
        )
        print(
            f"warning: run {args.run_id!r} does not record which {what} its finished scenes "
            f"were made with, and {then}. If "
            f"they may have been made with {flag}, choose another --run-id",
            file=sys.stderr,
        )
    files = write_plan_files(plan, out, str(args.run_id))
    lines = [f"wrote {files.script}"]
    if files.job_spec is not None:
        lines.append(f"wrote {files.job_spec}")
    elif files.job_spec_note:
        lines.append(files.job_spec_note)
    lines.append(f"--time from {plan.estimate_source}")
    lines.extend(job.notes)
    return PlannedJob(plan, files, tuple(lines), job.logs_dir, job.results_dir)


@dataclasses.dataclass(frozen=True)
class JobPlan:
    """A ``model run --slurm`` plan before anything is written: the plan, the two folders
    the script names, and the lines that say where the run's own GPU request and node
    features came from (none for the manifest's values)."""

    plan: SlurmPlan
    logs_dir: Path
    results_dir: Path
    notes: tuple[str, ...]


def plan_job(
    args: argparse.Namespace,
    manifest: Manifest,
    options: RunOptions,
    *,
    scenes: Mapping[str, Scene] | None = None,
    array: ArrayJob | None = None,
) -> JobPlan:
    """The plan ``model run --slurm`` writes, written nowhere. ``scenes`` are the selected
    scenes when the caller has read them already; ``array`` makes it one job array
    (``plan_sbatch``)."""
    spec = select_model(manifest, options.model)
    scenes_root = Path(args.scenes)
    if scenes is None:
        scenes = plan_scenes(scenes_root, options.scene_ids)
    site = _slurm_site(args)
    scratch_template, partition, gres, gres_source, constraint, constraint_source = site
    home = Path.home()
    logs_dir = Path(args.slurm_logs) if args.slurm_logs else home / "logs"
    results_dir = Path(args.slurm_results) if args.slurm_results else home / "results"
    plan = plan_sbatch(
        manifest,
        spec,
        scenes_root=scenes_root,
        scenes=scenes,
        run_id=str(args.run_id),
        out_root=Path(args.out),
        options=options,
        python=Path(args.slurm_python) if args.slurm_python else Path(sys.executable),
        logs_dir=logs_dir,
        results_dir=results_dir,
        partition=partition,
        scratch_template=scratch_template,
        gres=gres,
        constraint=constraint,
        array=array,
    )
    # Said only for a value this run set itself; the manifest's values need no note.
    notes: list[str] = []
    if gres is not None:
        notes.append(f"--gres from {gres_source}")
    if constraint is not None:
        notes.append(f"--constraint from {constraint_source}")
    return JobPlan(plan, logs_dir.resolve(), results_dir.resolve(), tuple(notes))


def _slurm_site(args: argparse.Namespace) -> tuple[str, str, str | None, str, str | None, str]:
    """What a job takes from the command line or the environment, validated: the scratch
    template, the partition, and the run's own GPU request and node features, each of the
    last two with where it came from. ``model run`` and ``model train`` share it."""
    scratch_template = args.slurm_scratch_template or os.environ.get(
        "COPERCEIVE_SLURM_SCRATCH_TEMPLATE"
    )
    if not scratch_template:
        raise BatchError(
            "No scratch template for the Slurm job. Set the cluster profile's "
            "scratch_template (for example /scratch/$USER/$SLURM_JOB_ID) and pass it with "
            "--slurm-scratch-template or COPERCEIVE_SLURM_SCRATCH_TEMPLATE."
        )
    partition = (args.slurm_partition or os.environ.get("COPERCEIVE_SLURM_PARTITION") or "").strip()
    if not partition:
        raise BatchError(
            "Choose a Slurm partition with --slurm-partition (or set "
            "COPERCEIVE_SLURM_PARTITION). Coperceive never guesses a site partition."
        )
    gres, gres_source = _slurm_override(args.slurm_gres, "--slurm-gres", "COPERCEIVE_SLURM_GRES")
    constraint, constraint_source = _slurm_override(
        args.slurm_constraint, "--slurm-constraint", "COPERCEIVE_SLURM_CONSTRAINT"
    )
    try:
        partition = validate_partition(partition)
        if gres is not None:
            gres = validate_gres(gres, gres_source)
        if constraint is not None:
            constraint = validate_constraint(constraint, constraint_source)
    except SlurmError as error:
        raise BatchError(str(error)) from error
    return str(scratch_template), partition, gres, gres_source, constraint, constraint_source


def train_command(args: argparse.Namespace) -> None:
    _guarded(_train, args)


def train_arguments(argv: Sequence[str]) -> argparse.Namespace:
    """``argv`` parsed as the arguments of ``coperceive model train``, by that command's own
    parser, so a caller that builds such a command line gets exactly what it would."""
    parser = argparse.ArgumentParser(prog="coperceive")
    add_parser(parser.add_subparsers(dest="command", required=True))
    return parser.parse_args(["model", "train", *argv])


def prepare_train(args: argparse.Namespace) -> tuple[Manifest, ModelSpec, TrainRequest]:
    """What ``model train`` checks and builds before it trains or plans anything: the run
    id, the manifest and model, ``--plugin-python``, and the request."""
    args.run_id = _check_run_id(str(args.run_id))
    manifest = _manifest(args)
    spec = select_model(manifest, args.model)
    _plugin_python(args)

    def path(value: str | None) -> Path | None:
        return Path(value) if value else None

    request = TrainRequest(
        out_root=Path(args.out),
        run_id=args.run_id,
        config=path(args.config),
        train_root=path(args.train_root),
        validate_root=path(args.validate_root),
        epochs=args.epochs,
        seed=args.seed,
        overrides=tuple(args.override),
        options=_options(list(args.option)),
        resume_from=path(args.resume_from),
        plugin_python=path(args.plugin_python),
    )
    return manifest, spec, request


def _train(args: argparse.Namespace) -> None:
    manifest, spec, request = prepare_train(args)
    if args.slurm:
        _emit_train_slurm(args, manifest, spec, request)
        return
    # Refused here, as model run refuses --submit: each changes what the job does. The job's
    # site options (--slurm-partition, --slurm-gres, --slurm-constraint, --slurm-logs,
    # --slurm-python, --slurm-scratch-template) are ignored without --slurm, as by model run.
    for flag, given in (
        ("--submit", args.submit),
        ("--stage-data", args.stage_data),
        ("--slurm-time", args.slurm_time is not None),
    ):
        if given:
            raise TrainError(
                f"{flag} needs --slurm: it applies only to a Slurm job. Add --slurm to write "
                f"the job script, or leave out {flag} to train here."
            )
    check_run_folder(check_request(manifest, spec, request), request)
    run_dir = request.out_root.resolve() / request.run_id
    log = run_dir / LOG_FILE
    print(f"run folder {run_dir}")
    print(f"log {log}", flush=True)
    with noted_stops() as asked:
        report = run_training(manifest, spec, request, parent_env=dict(os.environ), asked=asked)
        _end_training(report, log)


def _end_training(report: TrainReport, log: Path) -> None:
    """Print how the training ended and leave with the exit code for it."""
    code, count = report.exit_code, len(report.checkpoints)
    ended = f"exit {code}" if code >= 0 else f"ended by signal {_signal_name(code)}"
    print(
        f"training {ended}: {report.points} curve point{'' if report.points == 1 else 's'}, "
        f"{count} checkpoint{'' if count == 1 else 's'}",
        flush=True,  # a job at its time limit can be killed before this process has ended
    )
    if report.stopped:
        print(
            "Training was stopped before it ended. Finished epochs are in the run folder; the "
            "same command with --resume-from continues.",
            file=sys.stderr,
        )
        raise SystemExit(EXIT_STOPPED)
    if code != 0:
        with log.open("rb") as handle:
            handle.seek(max(0, log.stat().st_size - 4096))
            tail = handle.read().decode("utf-8", "replace").splitlines()[-12:]
        how = f"ended with exit code {code}" if code > 0 else f"was {ended}"
        print(f"The training process {how}. The end of {log}:", file=sys.stderr)
        print("\n".join(tail), file=sys.stderr)
        raise SystemExit(EXIT_CHILD)


def _signal_name(code: int) -> str:
    """The signal behind a child's negative exit code, by name where this system has one."""
    try:
        return signal.Signals(-code).name
    except ValueError:
        return str(-code)


@dataclasses.dataclass(frozen=True)
class PlannedTrain:
    """A written ``model train --slurm`` plan: the plan, the script's path, the lines the
    command prints before the script, and the Slurm log folder the script names."""

    plan: SlurmPlan
    script: Path
    lines: tuple[str, ...]
    logs_dir: Path


def plan_train_slurm(
    args: argparse.Namespace, manifest: Manifest, spec: ModelSpec, request: TrainRequest
) -> PlannedTrain:
    """Plan and write the job script of ``model train --slurm``; submit nothing."""
    site = _slurm_site(args)
    scratch_template, partition, gres, gres_source, constraint, constraint_source = site
    logs_dir = Path(args.slurm_logs) if args.slurm_logs else Path.home() / "logs"
    plan = plan_train_sbatch(
        manifest,
        spec,
        request,
        python=Path(args.slurm_python) if args.slurm_python else Path(sys.executable),
        logs_dir=logs_dir,
        partition=partition,
        scratch_template=scratch_template,
        time_limit=args.slurm_time,
        gres=gres,
        constraint=constraint,
        stage_data=bool(args.stage_data),
    )
    path = write_train_plan(plan, request.out_root, request.run_id)
    lines = [f"wrote {path}", f"--time from {plan.estimate_source}"]
    if gres is not None:
        lines.append(f"--gres from {gres_source}")
    if constraint is not None:
        lines.append(f"--constraint from {constraint_source}")
    return PlannedTrain(plan, path, tuple(lines), logs_dir.resolve())


def _emit_train_slurm(
    args: argparse.Namespace, manifest: Manifest, spec: ModelSpec, request: TrainRequest
) -> None:
    """Plan and write the training job; print its path and text; submit only with --submit."""
    job = plan_train_slurm(args, manifest, spec, request)
    for line in job.lines:
        print(line)
    print(job.plan.script, end="")
    if args.submit:
        print(f"job {submit(job.script)}")


CHECKPOINTS_FORMAT = "coperceive-training-checkpoints"


def checkpoints_command(args: argparse.Namespace) -> None:
    _guarded(_checkpoints, args)


def _checkpoints(args: argparse.Namespace) -> None:
    manifest = _manifest(args)
    train = manifest.train
    if train is None:
        raise TrainError(
            f"The {manifest.name} plugin does not declare training (its manifest has no "
            "train block), so it has no checkpoints to list."
        )
    run_id, run_dir = _training_run(args)
    found = list_checkpoints(run_dir, train.checkpoints)
    curve_path = run_dir / CURVE_FILE
    points = read_curve(curve_path).points if curve_path.is_file() else ()
    metric = train.curve.validation_metric
    best, reason = best_checkpoint(found, points, metric, train.curve.better)
    if args.json:
        values = validation_values(points, metric)
        document = {
            "format": CHECKPOINTS_FORMAT,
            "format_version": 1,
            "run_id": run_id,
            "metric": metric,
            "better": train.curve.better,
            "checkpoints": [
                {**dataclasses.asdict(item), "validation": values.get(item.epoch)} for item in found
            ],
            "best": None if best is None else best.name,
            "reason": reason,
        }
        print(json.dumps(document, indent=2, sort_keys=True))
        return
    width = max((len(item.name) for item in found), default=4)
    print(f"epoch  {'file'.ljust(width)}  {'bytes':>12}  modified (UTC)")
    for item in found:
        size = f"{item.size_bytes:>12}"
        print(f"{item.epoch:>5}  {item.name.ljust(width)}  {size}  {item.modified_utc}")
    print(f"best: {best.name} ({reason})" if best is not None else f"best: none ({reason})")
    if found:
        newest = shlex.quote(str(run_dir / found[-1].name))  # ready to paste into a shell
        print(f"resume: the same model train command with --resume-from {newest}")


def _training_run(args: argparse.Namespace) -> tuple[str, Path]:
    """The run id and the run folder ``<out>/<run-id>`` of a training, which must exist."""
    run_id = _check_run_id(str(args.run_id))
    run_dir = Path(args.out).resolve() / run_id
    if not run_dir.is_dir():
        raise TrainError(
            f"{run_dir} is not a folder, so it holds no training run. Check --out and "
            "--run-id: model train writes its run into <out>/<run-id>."
        )
    return run_id, run_dir


def curve_command(args: argparse.Namespace) -> None:
    _guarded(_curve, args)


def _curve(args: argparse.Namespace) -> None:
    manifest = _manifest(args)
    if manifest.train is None:
        raise TrainError(
            f"The {manifest.name} plugin does not declare training (its manifest has no "
            "train block), so it has no training curve."
        )
    if not MIN_POINTS <= args.points <= MAX_POINTS:
        raise TrainError(f"--points must be from {MIN_POINTS} to {MAX_POINTS}, not {args.points}.")
    run_id, run_dir = _training_run(args)
    view = curve_view(run_dir, run_id, manifest.name, manifest.train.curve, args.points)
    if args.json:
        print(json.dumps(view, sort_keys=True, allow_nan=False))
        return
    for line in view_lines(view):
        print(line)


def package_command(args: argparse.Namespace) -> None:
    _guarded(_package, args)


def _package(args: argparse.Namespace) -> None:
    manifest = _manifest(args)
    run_id = _check_run_id(str(args.run_id))
    packaged = package_checkpoint(
        manifest,
        Path(args.out),
        run_id,
        Path(args.to).expanduser(),
        checkpoint=args.checkpoint,
        reuse=args.reuse,
    )
    for line in packaged.lines:
        print(line)


def _slurm_override(flag_value: str | None, flag: str, variable: str) -> tuple[str | None, str]:
    """A run's own Slurm value and where it came from: the flag, else the environment
    variable (as ``--slurm-partition`` and ``COPERCEIVE_SLURM_PARTITION``), else none. Outer
    whitespace is dropped, as for the partition, and a flag or variable that is then empty
    counts as not given, so the manifest's value stays (a blank Node features field in the
    desktop app means the same). The value that remains is validated as it is."""
    for given, source in ((flag_value, flag), (os.environ.get(variable), variable)):
        value = (given or "").strip()
        if value:
            return value, source
    return None, flag


def _run_options(args: argparse.Namespace) -> RunOptions:
    return RunOptions(
        model=args.model,
        agent_ids=_csv(args.agents),
        source=args.source,
        scene_ids=_csv(args.scene_ids),
        raw_root=Path(args.raw_root) if args.raw_root else None,
        media_roots=tuple(Path(p) for p in args.media_root),
        artifacts_dir=Path(args.artifacts) if args.artifacts else None,
        auto_dependencies=not bool(args.no_auto_dependencies),
        options=_options(list(args.option)),
        frame_timeout_s=args.frame_timeout,
        run_timeout_s=args.run_timeout,
        cache=not bool(args.no_cache),
        hash_inputs=bool(args.hash_inputs),
        work_dir=Path(args.work) if args.work else None,
        force=bool(args.force),
        staging_seconds=args.staging_seconds,
        perturbation=load_perturbation(args.perturb) if isinstance(args.perturb, str) else None,
        repair=repair_selection(args),
        eval_protocol=args.protocol if isinstance(args.protocol, str) else None,
        evaluate=bool(args.evaluate),
        eval_config=Path(args.eval_config) if args.eval_config else None,
        eval_preset=args.eval_preset if isinstance(args.eval_preset, str) else None,
        plugin_python=Path(args.plugin_python) if args.plugin_python else None,
        capture_features=bool(args.capture_features),
        capture_max_bytes=args.capture_max_bytes,
    )


def _plugin_python(args: argparse.Namespace) -> Path | None:
    """``--plugin-python`` checked now: a bad path fails before anything runs or is submitted."""
    if not args.plugin_python:
        return None
    try:
        return check_plugin_python(Path(args.plugin_python))
    except ModelSpecError as exc:
        raise BatchError(str(exc)) from None


def _print_report(report: BatchReport, out: Path, run_id: str) -> None:
    for outcome in report.scenes:
        if outcome.error is not None:
            print(f"scene {outcome.scene_id}: failed: {outcome.error}")
        elif outcome.scene_id in report.skipped:
            print(f"scene {outcome.scene_id}: skipped, already written")
        else:
            cached = 1 if outcome.cached else 0
            print(
                f"scene {outcome.scene_id}: {outcome.frames} frames, {cached} cached, "
                f"{outcome.boxes} boxes"
            )
    print(f"wrote {out / run_id}")
    print(
        f"scenes {len(report.completed)} frames {report.frames_run} "
        f"cached {report.cache_hits} boxes {report.boxes}"
    )


def perturb_command(args: argparse.Namespace) -> None:
    _guarded(_perturb, args)


def _perturb(args: argparse.Namespace) -> None:
    spec = load_perturbation(str(args.perturb))
    root = Path(args.scenes)
    scene_id = str(args.scene)
    scene_dir = root / scene_id
    if not (scene_dir / "manifest.json").is_file():
        raise BatchError(f"scene {scene_id!r} is not under {root}")
    scene = read_scene(scene_dir)
    ego = str(args.ego) if isinstance(args.ego, str) else None
    export_perturbed_inputs(scene, spec, Path(args.out), ego_agent_id=ego)
    print(f"wrote {args.out}")


def clone_command(args: argparse.Namespace) -> None:
    _guarded(_clone, args)


def _clone(args: argparse.Namespace) -> None:
    plan = plan_clone(args.url, args.commit, args.package, args.python, args.results_root)
    registration = plan.registration
    code = json.dumps(dataclasses.asdict(registration.repository()), sort_keys=True)
    print(f"repository: {registration.clone_url}")
    print(f"commit: {registration.commit}")
    print(f"package: {registration.package}")
    interpreter = registration.python or "the plugin manifest's own"
    print(f"interpreter: {interpreter}")
    print(f"folder: {plan.target}")
    print(f"interpreter record: {plan.target}{RECORD_SUFFIX}")
    print(f"experiment model.code: {code}")
    print("command:")
    print(plan.command)
    if not args.run:
        print(
            "Nothing was run. Add --run to run this command on this machine. It runs only git, "
            "mkdir, find, id and, where it exists, timeout, and no code from the repository; a "
            "model run from the clone later does."
        )
        return
    sys.stdout.flush()  # the command writes to the same terminal
    returncode = _run_clone(plan.command, CLONE_LIMIT)
    if returncode != 0:
        print(
            f"The clone command stopped with exit code {returncode}; the line above says "
            "why. Nothing from the repository was run.",
            file=sys.stderr,
        )
        raise SystemExit(returncode)


def build_command(args: argparse.Namespace) -> None:
    _guarded(_build, args)


def _build(args: argparse.Namespace) -> None:
    plan = plan_build(str(args.code_dir), str(args.setup), args.python)
    print(f"folder: {plan.folder}")
    print(f"build folder: {plan.build}")
    print(f"setup script: {plan.setup}")
    print(f"interpreter: {plan.python}")
    print("command:")
    print(plan.command)
    if not args.run:
        print(
            "Nothing was run. Add --run to run this command on this machine. It runs the "
            "repository's setup script with that interpreter, in the build folder, and writes "
            "nothing into the clone."
        )
        return
    sys.stdout.flush()  # the command writes to the same terminal
    returncode = _run_clone(plan.command, BUILD_LIMIT, what="build")
    if returncode != 0:
        print(
            f"The build command stopped with exit code {returncode}; the line above says why.",
            file=sys.stderr,
        )
        raise SystemExit(returncode)


def _run_clone(command: str, limit: int, what: str = "clone") -> int:
    """Runs the command in its own process group, so that a time-out or Ctrl-C stops all of it."""
    process = subprocess.Popen(["sh", "-c", command], start_new_session=True)
    try:
        return process.wait(timeout=limit)
    except (subprocess.TimeoutExpired, KeyboardInterrupt) as stopped:
        _stop_group(process)
        if isinstance(stopped, KeyboardInterrupt):
            raise
        advice = (
            "Nothing from the repository was run; check the network of this machine and run "
            "the command again."
            if what == "clone"
            else "Remove the build folder it printed, then run the command again."
        )
        raise CodeError(
            f"The {what} command did not finish within {limit} seconds, so coperceive "
            f"stopped it. {advice}"
        ) from None


def _stop_group(process: subprocess.Popen[bytes]) -> None:
    """SIGTERM to the command's process group, then SIGKILL if it is still there 5 s later."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, sig)
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(timeout=5)
            return


def prune_command(args: argparse.Namespace) -> None:
    _guarded(_prune, args)


def _prune(args: argparse.Namespace) -> None:
    root = Path(args.out)
    if not root.is_dir():
        raise CacheError(f"not a directory: {root}")
    count = prune(root, run_id=args.run_id, plugin=args.plugin, model=args.model)
    print(f"pruned {count}")


def environment_for_run(parent: Mapping[str, str] | None = None) -> dict[str, str]:
    return dict(os.environ if parent is None else parent)


__all__ = [
    "JobPlan",
    "PlannedJob",
    "add_parser",
    "config_diff",
    "plan_job",
    "plan_slurm",
    "prepare_run",
    "print_planned",
    "run_arguments",
]
