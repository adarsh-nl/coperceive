# SPDX-License-Identifier: Apache-2.0
"""``coperceive experiment train``: an experiment with a train block as one Slurm training job.

The experiment and the ``--bind NAME=PATH`` values become the command line that
``coperceive model train --slurm`` would take (``model_train_argv``). That command's own
parser and planner then write and print the job script, so both commands write the same
file. The script is always printed first; ``--submit`` submits it after a confirmation, as
``experiment submit`` does, and always for a run id that has not run. ``experiment status``
follows the job and ``experiment fetch`` writes the run record of the training
(``training_run_record``).
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import math
import re
import shlex
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from coperceive.code_state import training_code
from coperceive.hpc.scheduler import JobState
from coperceive.models.batch import utc_now
from coperceive.models.commands import (
    PlannedTrain,
    plan_train_slurm,
    prepare_train,
    train_arguments,
)
from coperceive.models.curve import CURVE_FILE, best_checkpoint, list_checkpoints, read_curve
from coperceive.models.experiment_commands import (
    SUBMISSION_FORMAT,
    SUBMISSION_VERSION,
    TRAIN_KIND,
    ExperimentError,
    confirmed,
    default_run_id,
    experiment_from_document,
    file_sha256,
    guarded,
    load_experiment,
    problem_lines,
    submission_path,
)
from coperceive.models.package import validation_values
from coperceive.models.slurm import JobIdUnreadError, SlurmError, submit, validate_run_id
from coperceive.models.spec import (
    CONFIG_OVERRIDES,
    Manifest,
    ModelSpec,
    ModelSpecError,
    load_manifest,
    manifest_sha256,
)
from coperceive.models.train import TrainRequest
from coperceive.repro.capsule import training_problems
from coperceive.repro.experiment import Experiment, Override, RunRecord, TrainBlock
from coperceive.repro.schema import ReproError, fits

# The binding names of a training, and the model train flag each one stands for.
TRAIN_BINDINGS = {
    "manifest": "--manifest",
    "out": "--out",
    "config": "--config",
    "train_root": "--train-root",
    "validate_root": "--validate-root",
    "resume_from": "--resume-from",
    "plugin_python": "--plugin-python",
    "python": "--slurm-python",
    "logs": "--slurm-logs",
}
_SLURM_FLAGS = (
    ("slurm_partition", "--slurm-partition"),
    ("slurm_gres", "--slurm-gres"),
    ("slurm_constraint", "--slurm-constraint"),
    ("slurm_scratch_template", "--slurm-scratch-template"),
    ("slurm_time", "--slurm-time"),
)
_KEY = re.compile(r"[A-Za-z0-9_]+")
_SHA256 = re.compile(r"[0-9a-f]{64}")


def add_train_parser(add_parser: Callable[..., argparse.ArgumentParser]) -> None:
    """Add ``train`` with ``add_parser``, the ``add_parser`` of the experiment subcommands."""
    train = add_parser(
        "train",
        help="Write and print the training job of an experiment; submit it with --submit.",
        description=(
            "An experiment with a train block (the epochs, the seed, a resume) is planned as "
            "'coperceive model train --slurm' would plan it: the command checks the "
            "experiment and the bound paths, prints the equivalent 'model train' command "
            "line, then writes and prints exactly the job script that command writes. With "
            "--submit it then submits the script after a confirmation and writes "
            "<out>/.slurm/<run_id>.submission.json, which experiment status, cancel and fetch "
            "read. A run id that was submitted is refused; with --submit, so is one whose run "
            "folder exists."
        ),
    )
    train.add_argument(
        "experiment",
        metavar="FILE",
        help=(
            "The experiment file (JSON), or the experiment itself as JSON text (it starts "
            "with '{'), as the desktop app passes it."
        ),
    )
    train.add_argument(
        "--bind",
        action="append",
        default=[],
        metavar="NAME=PATH",
        help=(
            "Where a binding is on this cluster: out (required: the folder of training "
            "runs), config, train_root, validate_root, resume_from (the checkpoint to "
            "continue from), manifest, python, logs, plugin_python. Repeat for each."
        ),
    )
    train.add_argument(
        "--run-id", default=None, help="Run id; default the experiment id and the UTC time."
    )
    train.add_argument(
        "--option",
        action="append",
        default=[],
        metavar="K=V",
        help="A plugin option, as model train --option.",
    )
    train.add_argument(
        "--slurm-time",
        default=None,
        metavar="HH:MM:SS",
        help="The job's time limit (required: training has no estimate).",
    )
    train.add_argument("--stage-data", action="store_true", help="As model train --stage-data.")
    train.add_argument("--slurm-partition", default=None, help="As model train.")
    train.add_argument("--slurm-gres", default=None, help="This run's own GPU request.")
    train.add_argument("--slurm-constraint", default=None, help="This run's own node features.")
    train.add_argument("--slurm-scratch-template", default=None, help="As model train.")
    train.add_argument(
        "--submit",
        action="store_true",
        help=(
            "After the script is printed, submit it once you confirm: a question on a "
            "terminal (the answer defaults to no), --yes elsewhere."
        ),
    )
    train.add_argument(
        "--yes",
        action="store_true",
        help="With --submit: submit without asking. Read the script first: it runs as printed.",
    )
    train.add_argument(
        "--script-sha256",
        default=None,
        metavar="SHA256",
        help=(
            "With --submit: submit only when the script planned now has this sha256 (as "
            "sha256sum prints it for a script you wrote without --submit and read)."
        ),
    )
    train.set_defaults(func=train_command)


def train_command(args: argparse.Namespace) -> None:
    guarded(_train, args)


def given_experiment(given: str) -> Experiment:
    """The experiment ``given`` names: a file, or the experiment itself as JSON text."""
    if not given.lstrip().startswith("{"):
        return load_experiment(Path(given))
    try:
        document: object = json.loads(given)
    except ValueError as exc:
        raise ExperimentError(
            f"The experiment on the command line starts with '{{' but is not JSON ({exc}). "
            "Give one JSON object in quotes, or the path of an experiment file."
        ) from None
    return experiment_from_document(document, "The experiment on the command line")


def parse_train_bindings(values: Sequence[str]) -> dict[str, Path]:
    """``--bind NAME=PATH`` values of a training by name; ``out`` is required. A leading
    ``~`` is expanded."""
    bindings: dict[str, Path] = {}
    for item in values:
        name, sep, value = item.partition("=")
        if not sep or not name or not value:
            raise ExperimentError(f"--bind expects NAME=PATH, got {item!r}.")
        if name not in TRAIN_BINDINGS:
            raise ExperimentError(
                f"--bind {name}: not a binding of a training. Use one of "
                f"{', '.join(TRAIN_BINDINGS)}."
            )
        if name in bindings:
            raise ExperimentError(f"--bind {name} is given twice; give each binding once.")
        bindings[name] = Path(value).expanduser()
    if "out" not in bindings:
        raise ExperimentError(
            "Bind the folder of training runs with --bind out=PATH: an experiment holds no paths."
        )
    return bindings


def override_text(override: Override) -> str:
    """One config override as model train's ``KEY=VALUE``: a dotted key and a number, true or
    false. Anything else is refused: a training override changes one number or switch."""
    key = ".".join(override.path)
    if len(override.path) < 2 or any(_KEY.fullmatch(part) is None for part in override.path):
        raise ExperimentError(
            f"config.overrides names {json.dumps(list(override.path))}: a training override is "
            "a section and a key below it, each of letters, digits and '_', for example "
            '["train_params", "batch_size"].'
        )
    value = override.value
    if isinstance(value, bool):
        text = "true" if value else "false"
    elif isinstance(value, int):
        text = str(value)
    elif isinstance(value, float) and math.isfinite(value):
        text = repr(value)
    else:
        raise ExperimentError(
            f"config.overrides sets {key} to {json.dumps(value)}: a training override is a "
            "number, true or false. Write anything else into your training config."
        )
    return f"{key}={text}"


def model_train_argv(
    experiment: Experiment,
    bindings: Mapping[str, Path],
    *,
    run_id: str,
    options: Sequence[str] = (),
    slurm: Mapping[str, str | None] | None = None,
    stage_data: bool = False,
) -> list[str]:
    """The ``coperceive model train`` arguments that train ``experiment`` as one Slurm job.

    Every value is passed as ``--flag=value``, so a value that starts with ``-`` stays a
    value. The overrides keep the experiment's order.
    """
    train = check_trainable(experiment)
    argv: list[str] = []
    if "manifest" in bindings:
        argv.append(f"--manifest={bindings['manifest']}")
    elif experiment.model.plugin.startswith("-"):
        raise ExperimentError(
            f"Plugin name {experiment.model.plugin!r} starts with '-'; bind the manifest."
        )
    else:
        argv.append(experiment.model.plugin)
    argv += [f"--model={experiment.model.key}", f"--out={bindings['out']}", f"--run-id={run_id}"]
    for name in ("config", "train_root", "validate_root"):
        if name in bindings:
            argv.append(f"{TRAIN_BINDINGS[name]}={bindings[name]}")
    if train.epochs is not None:
        argv.append(f"--epochs={train.epochs}")
    if train.seed is not None:
        argv.append(f"--seed={train.seed}")
    argv += [f"--override={override_text(item)}" for item in experiment.config.overrides]
    keys = [item.partition("=")[0] for item in options]
    twice = sorted({key for key in keys if keys.count(key) > 1})
    if twice:
        raise ExperimentError(f"Option {twice[0]} is given twice; give each option once.")
    if CONFIG_OVERRIDES in keys:
        raise ExperimentError(
            f"The {CONFIG_OVERRIDES} option changes a checkpoint's config for an evaluation, and "
            "a training does not apply it. Write the values of the training config to change "
            "into the experiment file's config.overrides, and leave out this option."
        )
    argv += [f"--option={item}" for item in options]
    if train.resume != ("resume_from" in bindings):
        raise ExperimentError(
            "The experiment continues a training (train.resume is true): bind the checkpoint "
            "to continue from with --bind resume_from=PATH."
            if train.resume
            else "The experiment starts a new training (train.resume is false), so it takes no "
            "--bind resume_from. Leave it out, or write an experiment that resumes."
        )
    for name in ("resume_from", "plugin_python"):
        if name in bindings:
            argv.append(f"{TRAIN_BINDINGS[name]}={bindings[name]}")
    argv.append("--slurm")
    for name in ("python", "logs"):
        if name in bindings:
            argv.append(f"{TRAIN_BINDINGS[name]}={bindings[name]}")
    for key, flag in _SLURM_FLAGS:
        value = (slurm or {}).get(key)
        if value is not None:
            argv.append(f"{flag}={value}")
    if stage_data:
        argv.append("--stage-data")
    return argv


def check_trainable(experiment: Experiment) -> TrainBlock:
    """The experiment's train block; refused when it has none or breaks a rule of a training."""
    train = experiment.train
    if train is None:
        raise ExperimentError(
            "The experiment has no train block, so it evaluates a model: plan it with "
            "'coperceive experiment plan'. Add a train block (epochs, seed, resume) to train."
        )
    problems = training_problems(experiment.to_json())
    if problems:
        raise ExperimentError(problem_lines("The experiment cannot be trained", problems))
    return train


def check_train_bound(
    experiment: Experiment, manifest: Manifest, request: TrainRequest
) -> list[str]:
    """Hold the experiment's facts against the bound files. A fact that does not hold is
    refused; a fact nothing at plan time can check is a note, so none is dropped silently."""
    model = experiment.model
    if manifest.name != model.plugin:
        raise ExperimentError(
            f"The bound manifest is plugin {manifest.name}, the experiment names {model.plugin}."
        )
    notes: list[str] = []
    if model.plugin_version is not None and model.plugin_version != manifest.version:
        notes.append(
            f"the experiment names plugin version {model.plugin_version}, the manifest is "
            f"{manifest.version}"
        )
    if model.manifest_sha256 is not None and model.manifest_sha256 != manifest_sha256(manifest):
        notes.append(
            "the manifest file is not the one the experiment names (another sha256): the "
            f"plan uses it as it is now, so read the {manifest.name} plugin's train block"
        )
    wanted = experiment.config.base_sha256
    if wanted is not None and request.config is None:
        notes.append("config.base_sha256 is not checked: no config is bound")
    elif wanted is not None and request.config is not None:
        if file_sha256(request.config) != wanted:
            raise ExperimentError(
                f"{request.config} is missing or is not the training config "
                "config.base_sha256 names; bind the config the experiment was written for."
            )
    checkpoint = experiment.checkpoint
    resume = request.resume_from
    if resume is not None:
        if checkpoint.file_name is not None and checkpoint.file_name != resume.name:
            raise ExperimentError(
                f"The checkpoint to continue from is {resume.name}, the experiment names "
                f"{checkpoint.file_name}; bind resume_from to the checkpoint it was written for."
            )
        size = resume.stat().st_size if resume.is_file() else None
        wanted_size = checkpoint.size_bytes
        if wanted_size is not None and size is not None and size != wanted_size:
            raise ExperimentError(
                f"The checkpoint {resume.name} has {size} bytes, the experiment names "
                f"{checkpoint.size_bytes}; bind resume_from to the checkpoint it was written for."
            )
        if checkpoint.sha256 is not None or checkpoint.md5 is not None:
            notes.append(
                "the checkpoint's sha256 and md5 are not computed when planning (a checkpoint "
                "can be large); its file name and size are checked"
            )
    split, dataset = experiment.split, experiment.dataset
    stated = [*vars(split).values(), *vars(dataset).values()]
    if any(value is not None for value in stated):
        notes.append(
            "dataset and split are recorded as stated and not checked: the training's data "
            "folders are the plugin's own layout, not coperceive scenes"
        )
    if model.code is not None:
        notes.append(
            "model.code is not checked: a training runs the code installed in the plugin's "
            "environment"
        )
    return notes


def submitting_path(out: Path, run_id: str) -> Path:
    """The marker of a submission that was started: there from just before ``sbatch`` until
    the submission record is written, or until ``sbatch`` has refused the job."""
    return submission_path(out, run_id).with_name(f"{run_id}.train.submitting")


def _refuse_submitted(record: Path, run_id: str) -> None:
    if record.exists():
        raise ExperimentError(
            f"Run {run_id} was submitted already ({record}); its job script stays as it is. "
            "Choose another --run-id, or leave it out for a new one."
        )


def _open_submission(marker: Path, run_id: str) -> ExperimentError:
    """The refusal while the marker is there: a job may be queued that no record names."""
    return ExperimentError(
        f"A submission of run {run_id} was started and has not finished ({marker} is there), "
        "so its job may be queued without a record, and nothing is submitted a second time. "
        "If the command that started it may still be running, wait a minute and try again. "
        f"Otherwise look with squeue and sacct for a job whose name ends in -{run_id}. If "
        "there is one, that is the training: leave the file, and follow the job or cancel it "
        f"with scancel. If there is none, delete {marker} and submit again."
    )


def _planned(
    args: argparse.Namespace, *, new_run: bool
) -> tuple[Experiment, PlannedTrain, Manifest, ModelSpec, TrainRequest]:
    experiment = given_experiment(str(args.experiment))
    check_trainable(experiment)
    bindings = parse_train_bindings(list(args.bind))
    run_id = validate_run_id(str(args.run_id) if args.run_id else default_run_id(experiment))
    out = bindings["out"]
    _refuse_submitted(submission_path(out, run_id), run_id)
    marker = submitting_path(out, run_id)
    if marker.exists():
        raise _open_submission(marker, run_id)
    if new_run and (out / run_id).exists():
        raise ExperimentError(
            f"{out / run_id} exists: --submit always starts a new run and never trains into "
            "one that exists. Choose another --run-id, or leave it out for a new one."
        )
    slurm = {key: getattr(args, key) for key, _flag in _SLURM_FLAGS}
    argv = model_train_argv(
        experiment,
        bindings,
        run_id=run_id,
        options=list(args.option),
        slurm=slurm,
        stage_data=bool(args.stage_data),
    )
    train_args = train_arguments(argv)
    manifest, spec, request = prepare_train(train_args)
    notes = check_train_bound(experiment, manifest, request)
    print(f"experiment {experiment.id}")
    for note in notes:
        print(f"note: {note}")
    print("same job as: coperceive model train " + shlex.join(argv))
    job = plan_train_slurm(train_args, manifest, spec, request)
    for line in job.lines:
        print(line)
    print(job.plan.script, end="")
    return experiment, job, manifest, spec, request


def _train(args: argparse.Namespace) -> None:
    if args.yes and not args.submit:
        raise ExperimentError(
            "--yes answers the question of --submit; add --submit, or leave out --yes."
        )
    wanted = args.script_sha256
    if wanted is not None and (not args.submit or _SHA256.fullmatch(wanted) is None):
        raise ExperimentError(
            "--script-sha256 takes the 64 hexadecimal digits sha256sum prints for the script "
            "you read, and only with --submit. Correct it, or leave it out."
        )
    if not args.submit:
        _planned(args, new_run=False)
        return
    experiment, job, manifest, spec, request = _planned(args, new_run=True)
    run_id = request.run_id
    # Absolute: a relative path that starts with '-' would be an option to sbatch.
    script = job.script.resolve()
    planned_sha256 = hashlib.sha256(job.plan.script.encode("utf-8")).hexdigest()
    if wanted is not None and wanted != planned_sha256:
        raise ExperimentError(
            f"Nothing was submitted: the job script planned now has sha256 {planned_sha256}, "
            f"not {wanted}. Something it is planned from changed since you read it, for "
            f"example the plugin's manifest. The new script is in {script}: read it, then "
            "submit again."
        )
    if not confirmed(shlex.join(["sbatch", str(script)]), bool(args.yes)):
        raise ExperimentError("Nothing was submitted.")
    try:
        # Slurm does not make this folder: without it the job ends at once and leaves no log.
        job.logs_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ExperimentError(
            f"Nothing was submitted: the Slurm log folder {job.logs_dir} cannot be made "
            f"({exc}). Make it, or correct what is in its place, then submit again."
        ) from None
    path = submission_path(request.out_root, run_id)
    marker = submitting_path(request.out_root, run_id)
    try:
        marker.touch(exist_ok=False)  # of two commands at once, one makes it
    except FileExistsError:
        raise _open_submission(marker, run_id) from None
    except OSError as exc:
        raise ExperimentError(
            f"Nothing was submitted: {marker} cannot be written ({exc}). Free space or fix "
            "the folder, then submit again."
        ) from None
    try:
        # Another command may have submitted this run since _planned looked.
        _refuse_submitted(path, run_id)
        job_id = submit(script)
    except JobIdUnreadError as exc:
        raise ExperimentError(f"{exc}. {_open_submission(marker, run_id)}") from None
    except (ExperimentError, SlurmError):
        with contextlib.suppress(OSError):
            marker.unlink()
        raise
    print(f"job {job_id}")
    assert manifest.source is not None
    record = {
        "format": SUBMISSION_FORMAT,
        "format_version": SUBMISSION_VERSION,
        "kind": TRAIN_KIND,
        "run_id": run_id,
        "job_id": job_id,
        "job_name": job.plan.job_name,
        "submitted_utc": utc_now(),
        "script": str(script),
        "script_sha256": planned_sha256,
        "logs": str(job.logs_dir),
        # A training writes into <out>/<run_id> directly; fetch reads the run from there.
        "results": str(request.out_root.resolve()),
        "manifest": str(manifest.source.resolve()),
        "model_method": spec.zoo.method if spec.zoo is not None else None,
        "experiment": experiment.to_json(),
    }
    try:
        path.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    except OSError as exc:
        raise ExperimentError(
            f"Job {job_id} is submitted and will run, but {path} could not be written ({exc}). "
            "experiment status and fetch read that file; cancel the job with scancel "
            f"{job_id} if you cannot write it."
        ) from None
    with contextlib.suppress(OSError):  # the record alone refuses this run id from now on
        marker.unlink()
    print(f"wrote {path}")


def training_run_record(record: Mapping[str, object], state: JobState, run_dir: Path) -> RunRecord:
    """The ``run`` block of a training that ended: its checkpoints by epoch with the
    validation value of each, the best one by the plugin's rule, the sha256 of the files the
    plugin's package block names and of the curve file. Its status is ``complete`` for a
    completed job that wrote a checkpoint, ``partial`` for another end after a checkpoint and
    ``failed`` without one. What a training does not record (counts, timings, hardware, the
    plugin's commit) is null."""
    run_id, job_id = str(record["run_id"]), str(record["job_id"])
    try:
        manifest = load_manifest(Path(str(record.get("manifest"))))
    except ModelSpecError as exc:
        raise ExperimentError(
            f"The plugin manifest the training of run {run_id} was submitted with cannot be "
            f"read now ({exc}), and it says how the run's files are named."
        ) from None
    train = manifest.train
    if train is None:
        raise ExperimentError(
            f"The manifest of run {run_id}'s training no longer has a train block, so its run "
            "folder cannot be read. Fetch it with the manifest it was submitted with."
        )
    found = list_checkpoints(run_dir, train.checkpoints)
    curve_path = run_dir / CURVE_FILE
    curve = read_curve(curve_path) if curve_path.is_file() else None
    points = curve.points if curve is not None else ()
    metric, better = train.curve.validation_metric, train.curve.better
    best, _reason = best_checkpoint(found, points, metric, better)
    values = validation_values(points, metric)
    package = train.package.files if train.package is not None else ()
    files = [
        {"file_name": name, "sha256": file_sha256(run_dir / name)}
        for name in package
        if (run_dir / name).is_file() and not (run_dir / name).is_symlink()
    ]
    started = curve.header.get("created_utc") if curve is not None else None
    if not isinstance(started, str) or not fits(started, "utc_or_null"):
        started = None
    # A training that wrote no checkpoint failed, whatever its job's end: nothing can be
    # evaluated or resumed from it.
    if not found:
        status = "failed"
    else:
        status = "complete" if state is JobState.COMPLETED else "partial"
    counts = ("scenes", "frames_run", "cache_hits", "boxes_written")
    timings = ("staging_s", "conversion_s", "inference_s", "per_sample_s", "wall_s")
    block = {
        "run_id": run_id,
        "status": status,
        "started_utc": started,
        "ended_utc": None,
        "scheduler": {"kind": "slurm", "job_id": job_id, "array_task_id": None},
        "hardware": {"gpu": None},
        "code": {**training_code(run_dir).run_code(), "plugin_commit": None},
        "counts": dict.fromkeys(counts),
        "timings": dict.fromkeys(timings),
        "outputs": {"boxes": None},
        "eval_noise": None,
        "trained_with_noise": None,
        "loaded_model": None,
        "training": {
            "metric": metric,
            "better": better,
            "checkpoints": [
                {
                    "epoch": item.epoch,
                    "file_name": item.name,
                    "size_bytes": item.size_bytes,
                    "validation": values.get(item.epoch),
                }
                for item in found
            ],
            "best": best.name if best is not None else None,
            "files": files,
            "curve": None
            if curve is None
            else {
                "sha256": file_sha256(curve_path),
                "train_points": sum(1 for point in points if point.kind == "train"),
                "validation_points": sum(1 for point in points if point.kind == "validation"),
            },
        },
    }
    try:
        return RunRecord.from_json(block)
    except ReproError as exc:
        raise ExperimentError(f"The run record of run {run_id} cannot be written: {exc}") from None


__all__ = [
    "TRAIN_BINDINGS",
    "add_train_parser",
    "check_train_bound",
    "check_trainable",
    "given_experiment",
    "model_train_argv",
    "override_text",
    "parse_train_bindings",
    "submitting_path",
    "training_run_record",
]
