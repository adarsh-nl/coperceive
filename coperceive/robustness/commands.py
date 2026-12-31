# SPDX-License-Identifier: Apache-2.0
"""``coperceive robustness sweep``: run a grid of perturbations and write ``sweep.json``;
``coperceive robustness status``: the scheduler's state of a sweep's job array, per cell."""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import cast

from coperceive.errors import CoperceiveError
from coperceive.evaluation.config import ConfigError, load_config
from coperceive.evaluation.presets import reference_line
from coperceive.models.array_jobs import jobs_lines
from coperceive.models.batch import BatchError
from coperceive.models.cache import CacheError
from coperceive.models.commands import add_repair_arguments, repair_selection
from coperceive.models.faults import check_fault_target
from coperceive.models.registry import RegistryError, resolve_manifest
from coperceive.models.runner import PLUGIN_PYTHON_FLAG, check_plugin_python
from coperceive.models.slurm import (
    ARRAY_LIMIT_MAX,
    SlurmError,
    validate_constraint,
    validate_gres,
    validate_partition,
    validate_scratch_template,
)
from coperceive.models.spec import ModelSpecError, select_model
from coperceive.robustness.array import array_status
from coperceive.robustness.score_job import (
    DEFAULT_SCORE_TIME,
    check_score_flags,
    write_score_job,
)
from coperceive.robustness.sweep import (
    DEFAULT_ARRAY_LIMIT,
    DEFAULT_MAX_CELLS,
    EvalChoice,
    SlurmSettings,
    SweepError,
    SweepOptions,
    check_array_limit,
    check_not_submitted,
    default_eval,
    emit_slurm_files,
    load_grid,
    plan_slurm_array,
    preset_eval,
    requirement_warning,
    run_sweep,
    submit_slurm_array,
    sweep_preset,
    write_slurm_array,
)

_USER_ERRORS = (
    CoperceiveError,
    BatchError,
    CacheError,
    ConfigError,
    ModelSpecError,
    RegistryError,
    SlurmError,
    SweepError,
    OSError,
    ValueError,
)


def add_parser(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:  # type: ignore[type-arg]
    robustness = sub.add_parser(
        "robustness", help="Robustness sweeps of one model over one scene split."
    )
    commands = robustness.add_subparsers(dest="robustness_command", required=True)
    sweep = commands.add_parser(
        "sweep",
        help="Run a grid of seeded perturbations, evaluate every cell and write sweep.json.",
    )
    sweep.add_argument(
        "definition",
        help=(
            "Sweep definition: a YAML or JSON file path, or the YAML itself when it is not "
            "an existing file. Text that starts with { (after any leading white space) is "
            "always the definition itself. Axes are perturbation fields with value lists, "
            "plus an optional agents block that sweeps one field of a named agent's faults, "
            "for example agents: {'car-2': {pose_offset_x: [0, 0.5]}}."
        ),
    )
    _plugin_arguments(sweep)
    sweep.add_argument("--model", default=None, help="One model of the plugin; default: default.")
    sweep.add_argument("--scenes", required=True, help="Directory of schema 1 scenes.")
    sweep.add_argument("--scene-ids", default=None, help="Comma-separated scene ids.")
    sweep.add_argument("--out", required=True, help="Predictions root; sweep.json is written here.")
    sweep.add_argument(
        "--run-id",
        default="sweep",
        help=(
            "Run id prefix of the cells; default sweep (each cell gets a stable suffix). When a "
            "job array is recorded for it under --out, a cell that would run here (it has no "
            "complete run, or --force is given) and is not one of the array's tasks is refused."
        ),
    )
    sweep.add_argument("--agents", default=None, help="Comma-separated agent ids.")
    sweep.add_argument("--source", default=None)
    sweep.add_argument("--raw-root", default=None)
    sweep.add_argument("--media-root", action="append", default=[])
    sweep.add_argument("--option", action="append", default=[], metavar="K=V")
    sweep.add_argument(
        PLUGIN_PYTHON_FLAG,
        dest="plugin_python",
        default=None,
        metavar="PATH",
        help=(
            "The plugin's interpreter (full path to its python) for every cell instead of the "
            "manifest's environment; checked before anything runs, passed to a Slurm job as "
            "given."
        ),
    )
    sweep.add_argument("--frame-timeout", type=float, default=None)
    sweep.add_argument("--run-timeout", type=float, default=None)
    sweep.add_argument("--no-cache", action="store_true")
    sweep.add_argument("--hash-inputs", action="store_true")
    sweep.add_argument("--work", default=None, help="Work root; each cell uses <work>/<run_id>.")
    sweep.add_argument(
        "--force",
        action="store_true",
        help=(
            "Re-emit every cell even when its run exists, reusing the per-scene cache; the "
            "model runs for every scene the cache cannot answer. Leave it out to only score."
        ),
    )
    sweep.add_argument(
        "--score-only",
        action="store_true",
        help=(
            "Score the finished cells and write sweep.json; never run the model. Refused while "
            "a cell has no complete run under --out, and with --force. With --slurm: write one "
            "short job without a GPU that does this on the cluster."
        ),
    )
    sweep.add_argument(
        "--config",
        action="append",
        default=[],
        metavar="[NAME=]FILE",
        help=(
            "Evaluation config YAML; repeatable. Without a name the file stem is used; "
            "default: the eval spec's default config, recorded as 'default'."
        ),
    )
    sweep.add_argument(
        "--preset",
        default=None,
        metavar="ID",
        help=(
            "Score every cell under a built-in evaluation preset (as eval run --preset) and "
            "record its id and hash in sweep.json. `coperceive eval presets list` prints the "
            "ids. Not together with --config: a preset locks every key of the config."
        ),
    )
    add_repair_arguments(sweep)
    sweep.add_argument(
        "--max-cells",
        type=int,
        default=DEFAULT_MAX_CELLS,
        help=f"Refuse a sweep with more runs than this; default {DEFAULT_MAX_CELLS}.",
    )
    sweep.add_argument(
        "--slurm",
        action="store_true",
        help=(
            "Emit one sbatch per cell under <out>/.slurm/ and print each path; run nothing. "
            "Each cell also gets a job spec (<run_id>.job.json) beside its script when every "
            "value of the job fits the capsule format; otherwise one line for that cell "
            "says which value does not and what to change."
        ),
    )
    sweep.add_argument(
        "--slurm-array",
        action="store_true",
        help=(
            "With --slurm: emit one job array over the cells instead of one sbatch per cell, "
            "and print its limits first. Each task reads its cell from a task map beside the "
            "script. The cells' job specs go into one file beside it, for the capsules of "
            "their runs (coperceive repro export --capsule)."
        ),
    )
    sweep.add_argument(
        "--slurm-array-limit",
        type=int,
        default=None,
        metavar="N",
        help=(
            f"With --slurm-array: how many cells run at once; default {DEFAULT_ARRAY_LIMIT}, "
            f"at most {ARRAY_LIMIT_MAX}."
        ),
    )
    sweep.add_argument(
        "--submit",
        action="store_true",
        help=(
            "With --slurm-array: also sbatch the array and record its job id. With --slurm "
            "--score-only: also sbatch the scoring job."
        ),
    )
    sweep.add_argument(
        "--slurm-python", default=None, help="Interpreter on the node; default this one."
    )
    sweep.add_argument("--slurm-partition", default=None, help="Slurm partition for --slurm.")
    sweep.add_argument(
        "--slurm-gres",
        default=None,
        help=(
            "GPU request for --slurm, written as #SBATCH --gres: gpu:<count> or "
            "gpu:<type>:<count>. Default: the manifest's (gpu:1 for a GPU model)."
        ),
    )
    sweep.add_argument(
        "--slurm-constraint",
        default=None,
        help=(
            "Node features for --slurm, written as #SBATCH --constraint: feature names joined "
            "by '&' or by '|'. Default: the manifest's resources.slurm_constraint."
        ),
    )
    sweep.add_argument(
        "--slurm-time",
        default=None,
        metavar="HH:MM:SS",
        help=(
            "With --slurm --score-only: the scoring job's time limit (also D-HH:MM:SS); default "
            f"{DEFAULT_SCORE_TIME}. It is a limit, not an estimate."
        ),
    )
    sweep.add_argument("--slurm-logs", default=None, help="Slurm log directory; default ~/logs.")
    sweep.add_argument(
        "--slurm-results", default=None, help="Per-job results root; default ~/results."
    )
    sweep.add_argument(
        "--slurm-scratch-template",
        default=None,
        help="Scratch template for the job (default: $COPERCEIVE_SLURM_SCRATCH_TEMPLATE).",
    )
    sweep.set_defaults(func=sweep_command)
    status = commands.add_parser(
        "status",
        help="Ask the scheduler for the state of each cell of a sweep submitted as a job array.",
    )
    status.add_argument("--out", required=True, help="The sweep's predictions root (its --out).")
    status.add_argument("--run-id", default="sweep", help="The sweep's run id prefix.")
    status.set_defaults(func=status_command)


def _plugin_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("plugin", nargs="?", default=None, help="Plugin name (entry point).")
    parser.add_argument("--manifest", default=None, help="Manifest file instead of a name.")


def sweep_command(args: argparse.Namespace) -> None:
    _guarded(_sweep, args)


def status_command(args: argparse.Namespace) -> None:
    _guarded(_status, args)


def _status(args: argparse.Namespace) -> None:
    for line in array_status(Path(args.out), str(args.run_id)).lines():
        print(line)


def _guarded(action: Callable[[argparse.Namespace], None], args: argparse.Namespace) -> None:
    try:
        action(args)
    except _USER_ERRORS as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1) from None


def _check_slurm_flags(args: argparse.Namespace) -> None:
    """The Slurm flags depend on each other; a wrong combination is refused before any work."""
    if args.score_only:
        check_score_flags(args)
        return
    if args.slurm_time is not None:
        raise SweepError(
            "--slurm-time needs --slurm and --score-only: it is the time limit of the job that "
            "scores a finished sweep. The jobs that run the cells get coperceive's own estimate."
        )
    if args.slurm_array and not args.slurm:
        raise SweepError("--slurm-array needs --slurm")
    if args.slurm_array_limit is not None and not args.slurm_array:
        raise SweepError("--slurm-array-limit needs --slurm-array")
    if args.submit and not (args.slurm and args.slurm_array):
        raise SweepError(
            "--submit needs --slurm and --slurm-array: this command submits only the job "
            "array. The per-cell form writes one script per cell and submits nothing."
        )
    if args.slurm_array_limit is not None:
        check_array_limit(int(args.slurm_array_limit))


def _sweep(args: argparse.Namespace) -> None:
    _check_slurm_flags(args)
    grid = load_grid(_definition_text(args))
    manifest_path = (
        Path(args.manifest).expanduser().resolve() if isinstance(args.manifest, str) else None
    )
    manifest = resolve_manifest(args.plugin, manifest=manifest_path)
    preset_id = args.preset if isinstance(args.preset, str) else None
    choices = _eval_choices(cast(list[object], args.config), preset_id)
    options = SweepOptions(
        manifest=manifest,
        scenes=Path(args.scenes),
        out=Path(args.out),
        run_id=str(args.run_id),
        grid=grid,
        evals=choices,
        model=args.model,
        scene_ids=_csv(args.scene_ids),
        agent_ids=_csv(args.agents),
        source=args.source,
        raw_root=Path(args.raw_root) if isinstance(args.raw_root, str) else None,
        media_roots=tuple(Path(str(item)) for item in cast(list[object], args.media_root)),
        options=_options(cast(list[object], args.option)),
        frame_timeout_s=args.frame_timeout,
        run_timeout_s=args.run_timeout,
        cache=not bool(args.no_cache),
        hash_inputs=bool(args.hash_inputs),
        work_dir=Path(args.work) if isinstance(args.work, str) else None,
        force=bool(args.force),
        max_cells=int(args.max_cells),
        slurm=None,
        plugin_python=_plugin_python(args),
        repair=repair_selection(args),
        score_only=bool(args.score_only),
    )
    # Every cell is a perturbed run: a model that reads nothing from its frames is refused
    # before the first cell, and a manifest that does not say gets one warning.
    warning = check_fault_target(manifest, select_model(manifest, options.model))
    if warning is not None:
        print(f"warning: {warning}", file=sys.stderr)
    if args.slurm and args.score_only:
        write_score_job(args, options, _partition(args), submit=bool(args.submit))
        return
    if args.slurm:
        options = _with_slurm(options, args)
        if args.slurm_array:
            _emit_array(options, submit=bool(args.submit))
            return
        written = emit_slurm_files(options)
        for files in written:
            print(f"wrote {files.script}")
            if files.job_spec is None and files.job_spec_note:
                print(files.job_spec_note)
        specs = sum(files.job_spec is not None for files in written)
        print(f"emitted {len(written)} sbatch files for {grid.cell_count} cells; no job submitted")
        print(f"job specs beside the scripts: {specs} of {len(written)}")
        without = "--slurm and --force" if options.force else "--slurm"
        print(f"after the jobs copy their runs home, run the same command without {without}")
        return
    result = run_sweep(
        options,
        progress=print,
        warn=lambda line: print(f"warning: {line}", file=sys.stderr, flush=True),
    )
    print(f"wrote {result.path}")
    seeds = f"{len(grid.seeds)} seed" if len(grid.seeds) == 1 else f"{len(grid.seeds)} seeds"
    print(
        f"cells {grid.cell_count} ({grid.combination_count} perturbation combinations "
        f"x {seeds}), eval {len(choices)}"
    )
    preset = sweep_preset(choices)
    if preset is not None:
        print(reference_line(preset.reference))
        warning = requirement_warning(preset.id, result.cells)
        if warning is not None:
            print(warning)


def _emit_array(options: SweepOptions, *, submit: bool) -> None:
    """Plan the array, print its limits, then write it; submit only with --submit. An array
    of these cells that is already submitted is kept as it is, and shown as it is."""
    emission = plan_slurm_array(options)
    if submit:
        check_not_submitted(options, emission)
    for line in emission.limits.lines():
        print(line)
    paths = write_slurm_array(options, emission)
    earlier = emission.submitted
    for path in paths:
        print(f"{'wrote' if earlier is None else 'kept'} {path}")
    # The script as it is on disk: for a kept array that is the one that was submitted.
    print(paths[0].read_text(encoding="utf-8"), end="")
    if earlier is None and emission.plan.array is not None:
        for line in jobs_lines(options.out, options.run_id, emission.plan.array):
            print(line)
    cells = emission.limits.cells
    if submit:
        # The id is on the screen before the record is written: see submit_array.
        submit_slurm_array(options, emission, lambda job_id: print(f"job {job_id}", flush=True))
        print(f"submitted 1 job array for {cells} cells; see it with robustness status")
    elif earlier is not None:
        print(f"already submitted as job array {earlier.job_id}; see it with robustness status")
    else:
        print(f"emitted 1 job array for {cells} cells; no job submitted")
    # --force would run the model for every cell again (_check_recorded_array).
    last = ", --submit and --force" if options.force else " and --submit"
    print(
        "when every cell is completed, run the same command without --slurm, --slurm-array, "
        f"--slurm-array-limit{last} to score the cells and write sweep.json"
    )


def _partition(args: argparse.Namespace) -> str:
    partition = (args.slurm_partition or os.environ.get("COPERCEIVE_SLURM_PARTITION") or "").strip()
    if not partition:
        raise SweepError(
            "Choose a Slurm partition with --slurm-partition (or set "
            "COPERCEIVE_SLURM_PARTITION). Coperceive never guesses a site partition."
        )
    return validate_partition(partition)


def _with_slurm(options: SweepOptions, args: argparse.Namespace) -> SweepOptions:
    scratch = args.slurm_scratch_template or os.environ.get("COPERCEIVE_SLURM_SCRATCH_TEMPLATE")
    if not scratch:
        raise SweepError(
            "No scratch template for the Slurm jobs. Set the cluster profile's "
            "scratch_template (for example /scratch/$USER/$SLURM_JOB_ID) and pass it with "
            "--slurm-scratch-template or COPERCEIVE_SLURM_SCRATCH_TEMPLATE."
        )
    partition = _partition(args)
    # Outer whitespace is dropped and a blank value is "not given", as for `model run`.
    gres = (args.slurm_gres or "").strip() or None
    constraint = (args.slurm_constraint or "").strip() or None
    array_limit: int | None = None
    if args.slurm_array:
        array_limit = DEFAULT_ARRAY_LIMIT
        if args.slurm_array_limit is not None:
            array_limit = int(args.slurm_array_limit)
    home = Path.home()
    settings = SlurmSettings(
        python=Path(args.slurm_python)
        if isinstance(args.slurm_python, str)
        else Path(sys.executable),
        logs_dir=Path(args.slurm_logs) if isinstance(args.slurm_logs, str) else home / "logs",
        results_dir=(
            Path(args.slurm_results) if isinstance(args.slurm_results, str) else home / "results"
        ),
        partition=partition,
        scratch_template=validate_scratch_template(scratch),
        gres=None if gres is None else validate_gres(gres),
        constraint=None if constraint is None else validate_constraint(constraint),
        array_limit=array_limit,
    )
    return replace(options, slurm=settings)


def _plugin_python(args: argparse.Namespace) -> Path | None:
    """``--plugin-python`` as given, once it is checked: a bad path fails before any cell."""
    if not args.plugin_python:
        return None
    check_plugin_python(Path(args.plugin_python))
    return Path(args.plugin_python)


def _definition_text(args: argparse.Namespace) -> str:
    """The text of the file the definition names, else the definition itself: always for
    text that starts with ``{`` after any leading white space (as the app passes it), and
    for text that is no valid path here (one name over the system's limit raises OSError)."""
    raw = str(args.definition)
    if raw.lstrip().startswith("{"):
        return raw
    path = Path(raw)
    try:
        is_file = path.is_file()
    except OSError:
        return raw
    if is_file:
        return path.read_text(encoding="utf-8")
    return raw


def _eval_choices(values: list[object], preset_id: str | None = None) -> tuple[EvalChoice, ...]:
    if preset_id is not None:
        if values:
            raise SweepError(
                "--preset and --config cannot be used together: an evaluation preset locks "
                "every key of the evaluation config. Drop --config to score every cell under "
                "the preset, or drop --preset to score under your own config files."
            )
        return (preset_eval(preset_id),)
    if not values:
        return (default_eval(),)
    choices: list[EvalChoice] = []
    names: set[str] = set()
    for value in values:
        text = str(value)
        name, separator, path_text = text.partition("=")
        if separator == "":
            path_text = text
            name = Path(text).stem or "eval"
        else:
            name = name.strip()
        if not name:
            raise SweepError(f"--config {text!r} has an empty name")
        if name in names:
            raise SweepError(f"--config names {name!r} twice")
        path = Path(path_text)
        choices.append(EvalChoice(name, load_config(path), str(path)))
        names.add(name)
    return tuple(choices)


def _options(values: list[object]) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in values:
        key, separator, value = str(item).partition("=")
        if separator == "" or not key:
            raise SweepError(f"--option expects K=V, got {item!r}")
        out[key] = value
    return out


def _csv(value: object) -> tuple[str, ...] | None:
    if not isinstance(value, str):
        return None
    return tuple(part.strip() for part in value.split(",") if part.strip())


__all__ = ["add_parser"]
