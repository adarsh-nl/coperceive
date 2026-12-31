# SPDX-License-Identifier: Apache-2.0
"""``coperceive model train``: start a plugin's training entry, follow its log into the
curve file, and write the Slurm job for the same command (docs/design/v02-a4-training-runs.md).

The plugin's ``train`` block says what the entry needs and what it writes. The parent
starts it as a subprocess in the plugin's interpreter (argv list, no shell, the allow-listed
environment of a model run without the manifest's secrets), sends its output to
``<out>/<run-id>/train.log`` and never imports the plugin or its dependencies. A resumed
run is the same command with ``--resume-from``: the argv gains that one pair and nothing
else changes.
"""

from __future__ import annotations

import contextlib
import os
import re
import shlex
import signal
import subprocess
import sys
import time
from collections.abc import Generator, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import FrameType

from coperceive.code_state import (
    code_of_training,
    put_statement,
    stored_statement,
    training_statement,
)
from coperceive.errors import CoperceiveError
from coperceive.models.curve import (
    CURVE_FILE,
    Checkpoint,
    CurveError,
    CurveFollower,
    list_checkpoints,
)
from coperceive.models.runner import ALLOWED_ENV, child_environment, plugin_interpreter
from coperceive.models.slurm import (
    SLURM_DIR,
    SlurmPlan,
    check_header_values,
    coperceive_root,
    interpreter_module,
    module_lines,
    pythonpath_line,
    resource_request,
    sbatch_header,
    validate_logs_dir,
    validate_partition,
    validate_run_id,
    validate_scratch_template,
)
from coperceive.models.spec import (
    CONFIG_OVERRIDES,
    TRAIN_NEEDS,
    Manifest,
    ModelSpec,
    TrainSpec,
    check_options,
    checkpoint_pattern,
    render_argv,
)

LOG_FILE = "train.log"  # the training's own output, in the run folder
EXIT_CHILD = 3  # the training process ended with a non-zero code
EXIT_STOPPED = 4  # this command was interrupted (Ctrl-C, or the scheduler's TERM)
# The job script's trap. A scheduler may signal the job's shell alone, so the trap passes the
# stop on to model train, which runs in the background: for a command in the foreground bash
# would run the trap only after that command has ended. INT is trapped as well: without that
# it would end the shell and leave the background command running.
STOP_TRAP = (
    "trap 'AGAIN=1; "
    'kill -TERM "$TRAIN" 2>/dev/null; '
    'echo "stop requested: waiting for model train to end" >&2'
    "' TERM INT"
)
TIME_SOURCE = "--slurm-time (training has no estimate, so the limit is the one you gave)"
_RUN_ID = re.compile(r"[A-Za-z0-9._-]+")
_TIME = re.compile(r"(?:[0-9]{1,3}-)?[0-9]{1,3}:[0-5][0-9]:[0-5][0-9]")
_NUMBER = r"[-+]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][-+]?[0-9]+)?"
_OVERRIDE = re.compile(rf"([A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)+)=(?:true|false|{_NUMBER})")
_NEED_FLAGS = {
    "config": "--config",
    "train_root": "--train-root",
    "validate_root": "--validate-root",
}


class TrainError(CoperceiveError):
    """The training run could not be planned or started."""


@dataclass(frozen=True)
class TrainRequest:
    out_root: Path
    run_id: str
    config: Path | None = None
    train_root: Path | None = None
    validate_root: Path | None = None
    epochs: int | None = None
    seed: int | None = None
    overrides: tuple[str, ...] = ()
    options: Mapping[str, str] | None = None
    resume_from: Path | None = None
    plugin_python: Path | None = None


@dataclass(frozen=True)
class TrainReport:
    run_dir: Path
    exit_code: int  # of the training process; negative when a signal ended it
    stopped: bool  # this command was interrupted and stopped the training process
    points: int  # curve points appended by this invocation
    checkpoints: tuple[Checkpoint, ...]


def check_time_limit(value: str | None) -> str:
    """The job's time limit, which a training job has to be given: nothing estimates it."""
    text = (value or "").strip()
    if not text:
        raise TrainError(
            "Training has no time estimate, so the job needs its limit from you: pass "
            "--slurm-time HH:MM:SS (or D-HH:MM:SS), for example --slurm-time 02:00:00. The "
            "scheduler stops the job at that limit; finished epochs stay in the run folder "
            "and the same command with --resume-from continues. No job script was written."
        )
    if _TIME.fullmatch(text) is None or not text.strip("0:-"):
        raise TrainError(
            f"--slurm-time {text!r} is not a time limit coperceive writes into a job "
            "script. Use HH:MM:SS or D-HH:MM:SS, for example 02:00:00 or 1-00:00:00."
        )
    return text


def check_request(manifest: Manifest, spec: ModelSpec, request: TrainRequest) -> TrainSpec:
    """Refuse, before anything starts or is written, a request the plugin cannot train
    from; returns the plugin's train block. Every message says what to pass instead."""
    train = manifest.train
    if train is None:
        raise TrainError(
            f"The {manifest.name} plugin does not declare training: its manifest has no "
            "train block, so there is nothing to start. Choose a plugin whose manifest "
            "has one (coperceive model inspect PLUGIN prints it)."
        )
    if request.run_id in {"", ".", ".."} or _RUN_ID.fullmatch(request.run_id) is None:
        raise TrainError(
            f"The run id {request.run_id!r} cannot name a run folder: use only letters, "
            "digits, '.', '_' and '-'."
        )
    if request.run_id.startswith("-"):
        raise TrainError(
            f"The run id {request.run_id!r} starts with '-': a command line reads such a word "
            "as an option, and so would the job's inner command. Start the run id with a "
            "letter or a digit."
        )
    paths = _need_paths(request)
    resume = request.resume_from
    given = [request.out_root, request.plugin_python, resume, *paths.values()]
    if any(ord(ch) < 32 or ord(ch) == 127 for path in given if path for ch in str(path)):
        raise TrainError("A path with a line break or control character cannot be used here.")
    for name, flag in _NEED_FLAGS.items():
        path = paths[name]
        if name in train.needs and path is None:
            raise TrainError(f"Training with the {manifest.name} plugin needs {flag}; pass it.")
        if name not in train.needs and path is not None:
            raise TrainError(
                f"The {manifest.name} plugin's training does not take {flag}; leave it out."
            )
        if path is not None and not (path.is_file() if name == "config" else path.is_dir()):
            kind = "a file" if name == "config" else "a folder"
            raise TrainError(f"{flag} {str(path)!r} is not {kind} that exists; check the path.")
    if request.epochs is not None and request.epochs < 1:
        raise TrainError(f"--epochs must be at least 1, got {request.epochs}.")
    if request.seed is not None and not 0 <= request.seed < 2**32:
        raise TrainError(f"--seed must be between 0 and 4294967295, got {request.seed}.")
    seen: set[str] = set()
    for item in request.overrides:
        match = _OVERRIDE.fullmatch(item)
        allowed = ", ".join(train.overrides) or "none"
        if match is None or match.group(1).split(".")[0] not in train.overrides:
            raise TrainError(
                f"--override {item!r} is not accepted. Write KEY=VALUE where KEY is a dotted "
                f"path under one of the config sections this plugin lets a run change "
                f"({allowed}) and VALUE is a number, true or false, for example "
                "train_params.batch_size=2. Anything else belongs in your config file."
            )
        if match.group(1) in seen:
            raise TrainError(f"--override names {match.group(1)} twice; give each key once.")
        seen.add(match.group(1))
    options = check_options(spec, request.options or {})
    if options.get(CONFIG_OVERRIDES):
        raise TrainError(
            f"--option {CONFIG_OVERRIDES} changes a checkpoint's config for an evaluation run; "
            "training does not apply it. Change a training value with --override "
            "SECTION.KEY=VALUE (for example train_params.batch_size=2), or in your config "
            "file, and leave out this option. No job was started or written."
        )
    named = checkpoint_pattern(train.checkpoints)
    if resume is not None and (not resume.is_file() or named.fullmatch(resume.name) is None):
        raise TrainError(
            f"--resume-from {str(resume)!r} is not a checkpoint file of this plugin: an "
            f"existing file named like {train.checkpoints}, as a training run writes them "
            "into its run folder."
        )
    return train


def check_run_folder(train: TrainSpec, request: TrainRequest, *, planning: bool = False) -> None:
    """Refuse a new training in a run folder that already holds checkpoints: the training
    would continue from them by itself or write over them. A folder that holds no checkpoint
    (only the log and curve file of a refused or failed start) is used again, and both are
    appended to. Called before a run starts and before a job script is written."""
    if request.resume_from is not None:
        return
    run_dir = request.out_root.resolve() / request.run_id
    held = held_checkpoints(run_dir, train.checkpoints)
    if held:
        count = "1 checkpoint" if len(held) == 1 else f"{len(held)} checkpoints"
        raise TrainError(
            f"{run_dir} already holds a training run ({count}). To continue it, run the same "
            f"command with --resume-from {run_dir / held[-1]}; to start again, choose another "
            "--run-id." + (" No job script was written." if planning else "")
        )


def _need_paths(request: TrainRequest) -> dict[str, Path | None]:
    """The request's value for each name of ``TRAIN_NEEDS``."""
    values = (request.config, request.train_root, request.validate_root)
    return dict(zip(TRAIN_NEEDS, values, strict=True))


def _tail_words(request: TrainRequest, roots: Mapping[str, str]) -> list[tuple[str, str]]:
    """The (flag, value) pairs both the child's argv and the job's inner command end with,
    in one fixed order with ``--resume-from`` last. Paths are absolute, so no value starts
    with ``-``; ``roots`` replaces a dataset root by its staged place inside a job."""
    words: list[tuple[str, str]] = []
    for name, path in _need_paths(request).items():
        if path is not None:
            words.append((_NEED_FLAGS[name], roots.get(name) or str(path.resolve())))
    if request.epochs is not None:
        words.append(("--epochs", str(request.epochs)))
    if request.seed is not None:
        words.append(("--seed", str(request.seed)))
    words.extend(("--override", item) for item in request.overrides)
    if request.resume_from is not None:
        # Made absolute, not resolved: the plugin recognises a checkpoint by its file name,
        # which a link may give to a file stored under another name.
        words.append(("--resume-from", os.path.abspath(request.resume_from)))
    return words


def train_argv(
    manifest: Manifest, spec: ModelSpec, request: TrainRequest, *, python: Path
) -> list[str]:
    """The training entry's argv: the manifest's ``train.command`` with its placeholders
    filled ({work_dir} is the run folder), then the fixed arguments of the spec."""
    assert manifest.source is not None
    run_dir = request.out_root.resolve() / request.run_id
    argv = render_argv(
        manifest,
        "train",
        python=python,
        plugin_dir=manifest.source.parent,
        work_dir=run_dir,
        model=spec.key,
        options=check_options(spec, request.options or {}),
    )
    argv.extend(["--run-dir", str(run_dir)])
    for flag, value in _tail_words(request, {}):
        argv.extend([flag, value])
    return argv


@contextlib.contextmanager
def noted_stops() -> Generator[list[int], None, None]:
    """Until the block ends, TERM and INT go into the list this gives and do not end this
    process. A stop can come twice (from the scheduler and from the job script, or a cancel
    after the time limit), and the second must not cut off what the first one started."""
    asked: list[int] = []

    def note(signum: int, _frame: FrameType | None) -> None:
        # Only noted here: run_training stops the child between two reads of the log, so a
        # signal can never cut the follower off in the middle of a write.
        asked.append(signum)

    previous = {sig: signal.signal(sig, note) for sig in (signal.SIGTERM, signal.SIGINT)}
    try:
        yield asked
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def run_training(
    manifest: Manifest,
    spec: ModelSpec,
    request: TrainRequest,
    *,
    parent_env: Mapping[str, str],
    poll_s: float = 1.0,
    asked: list[int] | None = None,
) -> TrainReport:
    """Run the training entry here and follow its log into the curve file until it ends.
    ``asked`` is the list of a ``noted_stops`` block the caller is in, for a caller that has
    something to finish after a stop; without it, stops are noted while the entry runs."""
    train = check_request(manifest, spec, request)
    check_run_folder(train, request)
    assert manifest.source is not None
    plugin_dir = manifest.source.parent
    run_dir = request.out_root.resolve() / request.run_id
    log_path = run_dir / LOG_FILE
    python, _source = plugin_interpreter(
        manifest.environment, plugin_dir=plugin_dir, override=request.plugin_python
    )
    argv = train_argv(manifest, spec, request, python=python)
    env = child_environment(manifest, plugin_dir=plugin_dir, work_dir=run_dir, parent=parent_env)
    for name in manifest.environment.secrets:
        # The log holds the child's output as it is written, so the child gets no secret.
        if name not in ALLOWED_ENV:
            env.pop(name, None)
    env["PYTHONUNBUFFERED"] = "1"
    run_dir.mkdir(parents=True, exist_ok=True)
    header = {"plugin": manifest.name, "model": spec.key, "run_id": request.run_id}
    curve_path = run_dir / CURVE_FILE
    try:
        follower = CurveFollower(log_path, curve_path, train.curve, header=header)
    except CurveError as exc:
        raise TrainError(
            f"The run folder's curve file cannot be continued: {exc.fact} Move it away or "
            "choose another --run-id. Nothing was started."
        ) from None
    held = _checkpoint_stamps(run_dir, train.checkpoints)
    continued = bool(held) or follower.continues
    stated = stored_statement(run_dir)
    code_now = code_of_training(run_dir, continued=continued, resume_from=request.resume_from)
    following = True

    def follow() -> int:
        # Following never ends the supervision: a curve file that cannot be written (a full
        # disk, a quota) stops the following, noted once, and the training goes on.
        nonlocal following
        if not following:
            return 0
        try:
            return follower.poll()
        except OSError as exc:
            following = False
            print(
                f"The curve file {curve_path} could not be written ({exc}), so it stops "
                f"here. The training continues and {log_path} keeps its whole output; after "
                "freeing space, a resume of this run fills the curve file in from that log.",
                file=sys.stderr,
                flush=True,
            )
            return 0

    points = 0
    noted = noted_stops() if asked is None else contextlib.nullcontext(asked)
    with noted as stops, log_path.open("ab") as log:
        process = subprocess.Popen(  # noqa: S603 - argv list, no shell, allow-listed env
            argv,
            shell=False,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            env=env,
            cwd=str(run_dir),
            start_new_session=True,
        )
        try:
            put_statement(run_dir, training_statement(code_now))
            while process.poll() is None and not stops:
                points += follow()
                time.sleep(poll_s)
        except BaseException:
            # The training started its own session: nothing that goes wrong here may
            # leave it running unsupervised.
            _stop(process)
            raise
        # A training that ended by itself with 0 just before the stop was seen is finished.
        finished = process.poll() == 0
        if stops and not finished:
            _stop(process)
        code = process.wait()
        # A stop from here on finds a training that has ended.
        stopped = bool(stops) and not finished
    points += follow()
    # A resume that was refused, or failed at its start, made nothing in the folder: what the
    # folder said about the code of its checkpoints still holds.
    idle = continued and following and not points
    if idle and _checkpoint_stamps(run_dir, train.checkpoints) == held:
        put_statement(run_dir, stated)
    return TrainReport(
        run_dir=run_dir,
        exit_code=code,
        stopped=stopped,
        points=points,
        checkpoints=tuple(list_checkpoints(run_dir, train.checkpoints)),
    )


def held_checkpoints(run_dir: Path, template: str) -> list[str]:
    """The names of the checkpoint files directly inside the run folder, by epoch. A link
    with such a name counts too: this list decides whether a new start is refused, while
    ``list_checkpoints`` (the report and ``model checkpoints``) lists plain files only."""
    pattern = checkpoint_pattern(template)
    found: list[tuple[int, str]] = []
    for name in os.listdir(run_dir) if run_dir.is_dir() else ():
        match = pattern.fullmatch(name)
        if match is not None:
            found.append((int(match.group(1)), name))
    return [name for _epoch, name in sorted(found)]


def _checkpoint_stamps(run_dir: Path, template: str) -> dict[str, tuple[int, int] | None]:
    """Size and time of each checkpoint file the folder holds, to see whether one was added
    or written again; ``None`` for a link that leads nowhere."""
    stamps: dict[str, tuple[int, int] | None] = {}
    for name in held_checkpoints(run_dir, template):
        try:
            status = (run_dir / name).stat()
        except OSError:
            stamps[name] = None
        else:
            stamps[name] = (status.st_size, status.st_mtime_ns)
    return stamps


def _stop(process: subprocess.Popen[bytes], grace_s: float = 10.0) -> None:
    """TERM to the child's process group (it started its own session), then KILL."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(process.pid, sig)
        except OSError:
            return
        try:
            process.wait(timeout=grace_s)
            return
        except subprocess.TimeoutExpired:
            continue


def plan_train_sbatch(
    manifest: Manifest,
    spec: ModelSpec,
    request: TrainRequest,
    *,
    python: Path,
    logs_dir: Path,
    partition: str,
    scratch_template: str,
    time_limit: str | None,
    gres: str | None = None,
    constraint: str | None = None,
    stage_data: bool = False,
    repo_root: Path | None = None,
) -> SlurmPlan:
    """The job script for this training run, from the header, module and PYTHONPATH blocks
    ``model run`` in Slurm mode uses. The inner command is the same ``model train`` without
    the Slurm options; it writes into the run folder directly, and scratch holds only
    temporary files (and the dataset roots, with ``stage_data``)."""
    train = check_request(manifest, spec, request)
    limit = check_time_limit(time_limit)
    check_run_folder(train, request, planning=True)
    scratch_template = validate_scratch_template(scratch_template)
    check_header_values(manifest, spec, request.run_id, python)
    validate_logs_dir(logs_dir)
    request_gres, features = resource_request(
        train.gpu, spec.resources.slurm_constraint or None, gres, constraint
    )
    partition = validate_partition(partition)
    job_name = f"train-{manifest.name}-{request.run_id}"
    assert manifest.source is not None
    staged: dict[str, str] = {}
    staging: list[str] = []
    for name, path in _need_paths(request).items():
        if stage_data and path is not None and name != "config":
            place = f"$SCRATCH/data/{name}"
            staged[name] = place
            staging.append(f'mkdir -p "{place}"')
            # -L: a dataset folder made of links is copied as the files themselves.
            staging.append(f'rsync -aL {shlex.quote(str(path.resolve()) + "/")} "{place}/"')
    command = [shlex.quote(str(python)), "-m", "coperceive", "model", "train"]
    command += ["--manifest", shlex.quote(str(manifest.source.resolve()))]
    command += ["--model", shlex.quote(spec.key)]
    command += ["--out", shlex.quote(str(request.out_root.resolve()))]
    command += ["--run-id", shlex.quote(request.run_id)]
    for key, value in (request.options or {}).items():
        command.extend(["--option", shlex.quote(f"{key}={value}")])
    if request.plugin_python is not None:
        # Exactly as given: the node sees the path the user checked on the login node.
        command.extend(["--plugin-python", shlex.quote(str(request.plugin_python))])
    for flag, value in _tail_words(request, staged):
        # A staged place is double-quoted so the job expands $SCRATCH; the rest is quoted.
        word = f'"{value}"' if value in staged.values() else shlex.quote(value)
        command.extend([flag, word])
    interpreter = interpreter_module(python)
    root = coperceive_root() if repo_root is None else repo_root.resolve()
    lines = [
        "#!/bin/bash",
        f"# {job_name}: emitted by coperceive model train in Slurm mode; --time is the limit",
        "#   given for this run: training has no estimate (it depends on the data, the model",
        "#   and the number of epochs).",
        "# Checkpoints and the log go straight into the run folder, so a job stopped at its",
        "# limit keeps every finished epoch. Compute nodes install nothing and reach no index;",
        "# the plugin is already in the .venv.",
        *sbatch_header(
            job_name,
            partition=partition,
            request=request_gres,
            cpus=train.cpus,
            mem_gb=train.memory_gb,
            limit=limit,
            features=features,
            logs_dir=logs_dir,
            own_gres=gres is not None,
            own_constraint=constraint is not None,
        ),
        "",
        "set -euo pipefail",
        f'SCRATCH="{scratch_template}"',
        'mkdir -p "$SCRATCH"',
        "trap 'rm -rf \"$SCRATCH\"' EXIT",
        'export TMPDIR="$SCRATCH/tmp"',
        'mkdir -p "$TMPDIR"',
        "",
        *module_lines(python, interpreter, manifest.environment.modules),
        "",
        pythonpath_line(root),
        "",
        *staging,
        "# The exit status is kept: 3 means the training process failed, 4 that it was stopped.",
        "# At the time limit, or at a cancel, the scheduler may send TERM to this shell alone.",
        "# The trap passes it on to model train, which runs in the background because bash runs",
        "# no trap while it waits for a command in the foreground. A signal also ends 'wait'",
        "# early, so the shell waits again until model train has stopped the training and ended.",
        "TRAIN_COMMAND=(",
        " ".join(command),
        ")",
        "set +e",
        '"${TRAIN_COMMAND[@]}" &',
        "TRAIN=$!",
        STOP_TRAP,
        "AGAIN=1",
        'while [ -n "$AGAIN" ]; do',
        "  AGAIN=",
        '  wait "$TRAIN"',
        "  RC=$?",
        "done",
        "trap '' TERM INT  # model train has ended: a later signal leaves its exit status alone",
        "set -e",
        'echo "model train exit $RC"',
        'exit "$RC"',
        "",
    ]
    return SlurmPlan(
        job_name=job_name,
        scratch_template=scratch_template,
        partition=partition,
        gres=request_gres,
        cpus=train.cpus,
        mem_gb=train.memory_gb,
        interpreter_module=interpreter,
        time=limit,
        constraint=features,
        modules=manifest.environment.modules,
        scene_files=(),
        raw_files=(),
        command=tuple(command),
        script="\n".join(lines),
        estimate_source=TIME_SOURCE,
        own_gres=gres is not None,
        own_constraint=constraint is not None,
    )


def write_train_plan(plan: SlurmPlan, out_root: Path, run_id: str) -> Path:
    """``<out_root>/.slurm/<run_id>.train.sbatch``."""
    directory = out_root / SLURM_DIR
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{validate_run_id(run_id)}.train.sbatch"
    path.write_text(plan.script, encoding="utf-8")
    return path


__all__ = [
    "EXIT_CHILD",
    "EXIT_STOPPED",
    "LOG_FILE",
    "STOP_TRAP",
    "TrainError",
    "TrainReport",
    "TrainRequest",
    "check_request",
    "check_run_folder",
    "check_time_limit",
    "held_checkpoints",
    "noted_stops",
    "plan_train_sbatch",
    "run_training",
    "train_argv",
    "write_train_plan",
]
