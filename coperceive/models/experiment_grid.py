# SPDX-License-Identifier: Apache-2.0
"""``coperceive experiment grid`` and ``grid-status``: a grid of experiments as one job array.

A grid file (``coperceive-experiment-grid`` version 1, ``docs/spec/experiment-grid.md``) names
a base experiment and its axes: the model, the fault spec's seed and fields (the agent count
is ``max_agents``) and per-agent fault fields. The cells are the cartesian product of the
axes, the first axis outermost, the values in the file's order. Every cell is an experiment:
the base with the cell's values, with an id of its own.

Each cell is planned as ``coperceive experiment plan`` plans that experiment (the same
``model run`` command line, parser and checks), so every refusal of one run applies to each
cell. The cells then become the tasks of one job array: what differs per cell (the run id,
the model, the fault spec, the checkpoint file) is in the task map, never in shell code. The
base experiment's config overrides are every cell's, checked once per model against that
model's checkpoint. Cells that would need different headers or stage different scene files
are refused, because one array has one header and one staging list.

A cell's run id is the grid's run id and the 12 hex digits of the cell's experiment id. The
array's record and status are a robustness sweep's (``coperceive.robustness.array``); the
grid's own record is ``<out>/<run-id>.grid.json``.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import math
import re
import shlex
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import cast

import yaml

from coperceive.models.array_jobs import jobs_lines
from coperceive.models.batch import RunOptions
from coperceive.models.commands import plan_job, prepare_run, run_arguments
from coperceive.models.experiment_commands import (
    TRAINING_REFUSED,
    ExperimentError,
    check_bound,
    checked_config,
    confirmed,
    experiment_from_document,
    load_experiment,
    model_run_argv,
    parse_bindings,
)
from coperceive.models.overrides import Diff, diff_lines
from coperceive.models.registry import resolve_manifest
from coperceive.models.slurm import (
    ARRAY_LIMIT_MAX,
    SLURM_DIR,
    ArrayJob,
    ArrayTask,
    SlurmPlan,
    array_task_map,
    clock_seconds,
    model_closure,
    plan_scenes,
    validate_run_id,
    write_plan_files,
    write_text_atomic,
)
from coperceive.models.spec import Manifest, select_model
from coperceive.repro.capsule import array_run_id
from coperceive.repro.experiment import CheckpointRef, Experiment
from coperceive.repro.schema import fits, validate_experiment
from coperceive.robustness.array import (
    ArrayLimits,
    ArrayRecord,
    ArrayStatus,
    array_limits,
    array_status,
    check_no_open_submission,
    read_array_record,
    record_for,
    record_path,
    submit_array,
    submitted_record,
    write_array_record,
)
from coperceive.robustness.spec import PerturbationError, PerturbationSpec

GRID_FORMAT = "coperceive-experiment-grid"
GRID_VERSION = 1
RECORD_FORMAT = "coperceive-experiment-grid-record"
RECORD_VERSION = 1
RECORD_SUFFIX = ".grid.json"
_GRID_MAX_BYTES = 1024 * 1024
#: What an error calls a grid that was given as text, in place of its file's path.
_INLINE = Path("the grid on the command line")
_JOB_ID = re.compile(r"[0-9]{1,18}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_GRID_KEYS = ("format", "format_version", "experiment", "axes")
_AXIS_KEYS = ("name", "values", "agent", "sensor")

MODEL = "model"
SEED = "seed"
#: The fault spec's fields for every agent; ``max_agents`` is the agent count, ego included.
FAULT_FIELDS = (
    "latency_frames",
    "latency_ms",
    "packet_loss",
    "pose_noise_xy",
    "pose_noise_yaw",
    "max_agents",
    "agent_dropout",
)
#: The per-agent fields an axis can vary; ``sensor_dropout`` also names its sensor.
AGENT_FIELDS = (
    "pose_offset_x",
    "pose_offset_y",
    "pose_offset_z",
    "pose_offset_yaw",
    "time_offset_ms",
    "sensor_dropout",
)
AXIS_NAMES = (MODEL, SEED, *FAULT_FIELDS, *AGENT_FIELDS)
#: Names a reader may expect, refused with the reason and what to do instead.
REFUSED_AXES: Mapping[str, str] = {
    "comm_range": (
        "comm_range is not a grid axis. No model plugin of this coperceive takes the "
        "communication range as an option (the OpenCOOD plugin uses the range of the OpenCOOD "
        "installation it runs), and an experiment records no plugin options, so a cell could "
        "not record the range it ran with. To vary how many agents cooperate, use max_agents"
    ),
    "fusion": (
        "fusion is not a grid axis: a fusion method is a model of the plugin. Put the models "
        "whose fusion you want on the model axis; coperceive model list shows each model's "
        "fusion, and the grid's record names it for every cell"
    ),
    "lidar_calibration": (
        "lidar_calibration has six values per sensor and is not a grid axis; write it into "
        "the base experiment's fault spec"
    ),
    "drop": "drop is not a grid axis; use max_agents, or the base experiment's fault spec",
}
#: What every cell of one array shares, with the words a refusal uses for it.
_SHARED = (
    ("partition", "partitions"),
    ("gres", "GPU requests (--gres)"),
    ("constraint", "node features (--constraint)"),
    ("cpus", "CPUs per task"),
    ("mem_gb", "memory per task"),
    ("modules", "environment modules"),
    ("interpreter_module", "interpreter modules"),
    ("scene_files", "staged scene files"),
    ("raw_files", "staged raw files"),
)

AxisValue = str | int | float


@dataclass(frozen=True)
class GridAxis:
    """One varied field and its values in the file's order. ``agent`` is set for a per-agent
    field, ``sensor`` for ``sensor_dropout``."""

    name: str
    values: tuple[AxisValue, ...]
    agent: str | None = None
    sensor: str | None = None

    @property
    def label(self) -> str:
        if self.agent is None:
            return self.name
        if self.sensor is None:
            return f"{self.name}[{self.agent}]"
        return f"{self.name}[{self.agent}/{self.sensor}]"

    def to_json(self) -> dict[str, object]:
        out: dict[str, object] = {"name": self.name}
        if self.agent is not None:
            out["agent"] = self.agent
        if self.sensor is not None:
            out["sensor"] = self.sensor
        return {**out, "values": list(self.values)}


@dataclass(frozen=True)
class Grid:
    """A parsed grid file: the base experiment and its axes."""

    experiment: Experiment
    axes: tuple[GridAxis, ...]

    @property
    def cell_count(self) -> int:
        return math.prod(len(axis.values) for axis in self.axes)

    @property
    def has_model_axis(self) -> bool:
        return any(axis.name == MODEL for axis in self.axes)

    @property
    def models(self) -> tuple[str, ...]:
        """Every model a cell runs: the model axis's, or the base experiment's."""
        for axis in self.axes:
            if axis.name == MODEL:
                return tuple(str(value) for value in axis.values)
        return (self.experiment.model.key,)

    def combinations(self) -> tuple[tuple[AxisValue, ...], ...]:
        rows: list[tuple[AxisValue, ...]] = [()]
        for axis in self.axes:
            rows = [(*row, value) for row in rows for value in axis.values]
        return tuple(rows)


@dataclass(frozen=True)
class GridCell:
    index: int
    values: tuple[AxisValue, ...]
    experiment: Experiment
    run_id: str


# --- the grid file ------------------------------------------------------------------------


def read_grid(argument: str) -> Grid:
    """The grid ``experiment grid`` was given: a file's path, or, when it starts with ``{``,
    the grid itself as JSON, so the desktop app passes it in one word."""
    if not argument.lstrip().startswith("{"):
        return load_grid(Path(argument))
    try:
        size = len(argument.encode("utf-8"))
        document: object = json.loads(argument)
    except (ValueError, RecursionError) as exc:
        raise ExperimentError(
            f"The grid on the command line starts with {{ and is not JSON ({exc}). Correct it, "
            "or give the path of a grid file."
        ) from None
    if size > _GRID_MAX_BYTES:
        raise ExperimentError(f"{_INLINE} is larger than {_GRID_MAX_BYTES} bytes; write a file.")
    return parse_grid(document, _INLINE)


def load_grid(path: Path) -> Grid:
    """The grid in ``path`` (YAML, or JSON, which is YAML)."""
    try:
        with path.open("rb") as handle:
            data = handle.read(_GRID_MAX_BYTES + 1)
    except OSError as exc:
        raise ExperimentError(f"The grid file cannot be read: {exc}") from None
    if len(data) > _GRID_MAX_BYTES:
        raise ExperimentError(f"{path} is larger than {_GRID_MAX_BYTES} bytes; a grid is small.")
    try:
        document: object = yaml.safe_load(data.decode("utf-8"))
    except (UnicodeDecodeError, yaml.YAMLError) as exc:
        raise ExperimentError(f"{path} is not a YAML or JSON file ({exc}).") from None
    return parse_grid(document, path)


def parse_grid(document: object, path: Path) -> Grid:
    """Check a decoded grid file and read its experiment: a string names an experiment file
    relative to the grid file's folder, an object is the experiment itself."""
    if not isinstance(document, Mapping):
        raise ExperimentError(f"{path}: a grid file is one mapping with format, experiment, axes.")
    node = cast(Mapping[object, object], document)
    unknown = sorted(str(key) for key in node if key not in _GRID_KEYS)
    if unknown:
        raise ExperimentError(f"{path}: unknown key {unknown[0]!r}; the keys are {_GRID_KEYS}.")
    if node.get("format") != GRID_FORMAT or node.get("format_version") != GRID_VERSION:
        raise ExperimentError(
            f"{path}: set format: {GRID_FORMAT} and format_version: {GRID_VERSION}; another "
            "version needs another coperceive."
        )
    raw = node.get("experiment")
    if isinstance(raw, str) and raw:
        experiment = load_experiment((path.parent / raw).expanduser())
    elif isinstance(raw, Mapping):
        experiment = experiment_from_document(dict(cast(Mapping[str, object], raw)), str(path))
    else:
        raise ExperimentError(
            f"{path}: experiment must name an experiment file (relative to the grid file) or "
            "be the experiment itself."
        )
    items = node.get("axes")
    if not isinstance(items, list) or not items:
        raise ExperimentError(f"{path}: axes must be a list with at least one axis.")
    listed = enumerate(cast(list[object], items))
    axes = tuple(_axis(f"{path}: axes[{index}]", item) for index, item in listed)
    seen: set[tuple[str, str | None, str | None]] = set()
    for axis in axes:
        if (axis.name, axis.agent, axis.sensor) in seen:
            raise ExperimentError(f"{path}: the axis {axis.label} is given twice; merge it.")
        seen.add((axis.name, axis.agent, axis.sensor))
    return Grid(experiment, axes)


def _axis(where: str, raw: object) -> GridAxis:
    if not isinstance(raw, Mapping):
        raise ExperimentError(f"{where} must be a mapping with name and values.")
    node = cast(Mapping[object, object], raw)
    extra = sorted(str(key) for key in node if key not in _AXIS_KEYS)
    if extra:
        raise ExperimentError(f"{where}: unknown key {extra[0]!r}; an axis has {_AXIS_KEYS}.")
    name, agent, sensor = node.get("name"), node.get("agent"), node.get("sensor")
    if isinstance(name, str) and name in REFUSED_AXES:
        raise ExperimentError(f"{where}: {REFUSED_AXES[name]}.")
    if not isinstance(name, str) or name not in AXIS_NAMES:
        raise ExperimentError(f"{where}: unknown axis {name!r}; names: {', '.join(AXIS_NAMES)}.")
    if name in AGENT_FIELDS and not (isinstance(agent, str) and agent):
        raise ExperimentError(f"{where}: {name} is per agent; set agent to the agent's id.")
    if name not in AGENT_FIELDS and agent is not None:
        raise ExperimentError(f"{where}: {name} applies to every agent; remove agent.")
    if name == "sensor_dropout" and not (isinstance(sensor, str) and sensor):
        raise ExperimentError(f"{where}: sensor_dropout needs sensor, the sensor's id.")
    if name != "sensor_dropout" and sensor is not None:
        raise ExperimentError(f"{where}: only sensor_dropout takes a sensor; remove it.")
    agent_id, sensor_id = cast("str | None", agent), cast("str | None", sensor)
    items = node.get("values")
    if not isinstance(items, list) or not items:
        raise ExperimentError(f"{where}: values must be a list with at least one value.")
    values: list[AxisValue] = []
    for item in cast(list[object], items):
        value = _value(where, name, item, agent_id, sensor_id)
        if value in values:
            raise ExperimentError(f"{where}: the value {item!r} is given twice.")
        values.append(value)
    return GridAxis(name, tuple(values), agent_id, sensor_id)


def _value(where: str, name: str, raw: object, agent: str | None, sensor: str | None) -> AxisValue:
    """One value, checked by the fault spec's own rules for its field."""
    if name == MODEL:
        if not isinstance(raw, str) or not raw:
            raise ExperimentError(f"{where}: a model value is a model key, not {raw!r}.")
        return raw
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw):
        raise ExperimentError(f"{where}: {name} value {raw!r} is not a finite number.")
    body: dict[str, object] = {name: raw}
    if agent is not None:
        block: dict[str, object] = {name: raw} if sensor is None else {name: {sensor: raw}}
        body = {"agents": {agent: block}}
    try:
        spec = PerturbationSpec.from_json(body)
    except PerturbationError as error:
        raise ExperimentError(f"{where}: {name} value {raw!r}: {error}.") from None
    if agent is None:
        return cast(AxisValue, getattr(spec, name))
    return float(raw) + 0.0  # a per-agent field is a float in the spec, never -0.0


# --- the cells ----------------------------------------------------------------------------

_NO_CHECKPOINT = CheckpointRef(file_name=None, sha256=None, md5=None, size_bytes=None)


def cell_experiment(
    grid: Grid, values: Sequence[AxisValue], checkpoints: Mapping[str, CheckpointRef]
) -> Experiment:
    """The base experiment with one cell's values. A model other than the base's takes the
    checkpoint facts of its own bound file (``checkpoints``), no model code and no hash of a
    base config (the base's is its own model's config); a fault value goes into the fault
    spec, whose seed is also ``seeds.fault``."""
    base = grid.experiment
    model, checkpoint, config = base.model, base.checkpoint, base.config
    faulted = any(axis.name != MODEL for axis in grid.axes)
    body = cast(dict[str, object], json.loads(json.dumps(base.fault or {})))
    for axis, value in zip(grid.axes, values, strict=True):
        if axis.name == MODEL:
            if value != base.model.key:
                model = replace(base.model, key=str(value), code=None)
                checkpoint = checkpoints.get(str(value), _NO_CHECKPOINT)
                config = replace(base.config, base_sha256=None)  # the overrides stay
        elif axis.agent is None:
            body[axis.name] = value
        else:
            agents = cast(dict[str, object], body.setdefault("agents", {}))
            block = cast(dict[str, object], agents.setdefault(axis.agent, {}))
            if axis.sensor is None:
                block[axis.name] = value
            else:
                cast(dict[str, object], block.setdefault(axis.name, {}))[axis.sensor] = value
    fault, seeds = base.fault, base.seeds
    if faulted:
        try:
            spec = PerturbationSpec.from_json(body)
        except PerturbationError as error:
            raise ExperimentError(
                f"The fault spec of a cell is not valid: {error}. Change the base experiment's "
                "fault spec or the axis values."
            ) from None
        fault, seeds = spec.to_json(), replace(base.seeds, fault=spec.seed)
    return replace(
        base, model=model, checkpoint=checkpoint, config=config, fault=fault, seeds=seeds
    )


def expand(
    grid: Grid, run_id: str, checkpoints: Mapping[str, CheckpointRef] | None = None
) -> tuple[GridCell, ...]:
    """Every cell in order with its experiment and run id. Two cells that are the same
    experiment would be one run, and are refused."""
    cells: list[GridCell] = []
    seen: dict[str, int] = {}
    for index, values in enumerate(grid.combinations()):
        experiment = cell_experiment(grid, values, checkpoints or {})
        problems = experiment.problems()
        if problems:
            raise ExperimentError(f"Cell {index} does not fit the experiment format: {problems[0]}")
        cell_id = validate_run_id(f"{run_id}-{experiment.id.removeprefix('exp-')}")
        if cell_id in seen:
            raise ExperimentError(
                f"Cells {seen[cell_id]} and {index} are the same experiment, so they would be "
                "one run. Remove the value that makes no difference."
            )
        seen[cell_id] = index
        cells.append(GridCell(index, values, experiment, cell_id))
    return tuple(cells)


def cell_label(grid: Grid, cell: GridCell) -> str:
    pairs = zip(grid.axes, cell.values, strict=True)
    return ", ".join(f"{axis.label}={value}" for axis, value in pairs)


# --- planning -----------------------------------------------------------------------------


@dataclass(frozen=True)
class GridPlan:
    """A grid planned as one job array, nothing written. ``submitted`` is the record of the
    array already submitted for these same tasks; its files are then kept as they are."""

    grid: Grid
    cells: tuple[GridCell, ...]
    run_id: str
    out: Path
    plan: SlurmPlan
    limits: ArrayLimits
    submitted: ArrayRecord | None
    manifest: Manifest
    notes: tuple[str, ...]
    # Each model's checked config overrides, when the experiment has something to check.
    diffs: tuple[tuple[str, Diff], ...]


def default_grid_run_id() -> str:
    return f"grid-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"


def _checkpoint_paths(values: Sequence[str], grid: Grid) -> dict[str, Path]:
    found: dict[str, Path] = {}
    for item in values:
        key, sep, value = item.partition("=")
        if not sep or not key or not value:
            raise ExperimentError(f"--checkpoint expects MODEL=PATH, got {item!r}.")
        if key not in grid.models:
            raise ExperimentError(
                f"--checkpoint {key}: no cell runs model {key}; the grid's models are "
                f"{', '.join(grid.models)}."
            )
        if key in found:
            raise ExperimentError(f"--checkpoint {key} is given twice; give it once.")
        found[key] = Path(value).expanduser()
    return found


def _checkpoint_ref(path: Path) -> CheckpointRef:
    """What a cell of another model records of its bound checkpoint: the file name and size.
    Hashing a large file is slow on a login node; a run records the md5 it loaded."""
    name = path.name if fits(path.name, "name") else None
    size = path.stat().st_size if path.is_file() else None
    return CheckpointRef(file_name=name, sha256=None, md5=None, size_bytes=size)


def _checkpoint_options(
    grid: Grid, manifest: Manifest, paths: Mapping[str, Path], bound: Mapping[str, Path]
) -> dict[str, str]:
    """The checkpoint option of each model of the grid that takes one, checked against
    ``--checkpoint`` and the bindings: with a model axis every such model needs its own, and
    no model's checkpoint may be given twice."""
    options: dict[str, str] = {}
    for key in grid.models:
        spec = select_model(manifest, key)  # an unknown key lists the manifest's models
        option = None if spec.checkpoint is None else spec.checkpoint.option
        if option is None:
            if key in paths:
                raise ExperimentError(f"--checkpoint {key}: model {key} takes no checkpoint.")
            continue
        options[key] = option
        if grid.has_model_axis and f"option-{option}" in bound:
            raise ExperimentError(
                f"With a model axis, give each model's checkpoint with --checkpoint MODEL=PATH, "
                f"not --bind option-{option}: one file cannot be every model's checkpoint."
            )
        if key in paths and f"option-{option}" in bound:
            raise ExperimentError(
                f"--checkpoint {key}=PATH and --bind option-{option} both give model {key}'s "
                "checkpoint; give it once."
            )
        if grid.has_model_axis and key not in paths:
            raise ExperimentError(
                f"Model {key} takes its checkpoint through option {option}: give it with "
                f"--checkpoint {key}=PATH."
            )
    return options


def plan_grid(args: argparse.Namespace) -> GridPlan:
    """Plan every cell as ``experiment plan`` would, check that one array can hold them, and
    plan that array. Nothing is written or submitted."""
    grid = read_grid(str(args.grid))
    # Before the checks of an evaluation, whose refusals would say how to evaluate it.
    if grid.experiment.train is not None:
        raise ExperimentError(TRAINING_REFUSED)
    max_cells, limit = int(args.max_cells), int(args.slurm_array_limit)
    if max_cells < 1:
        raise ExperimentError("--max-cells must be at least 1; give the most cells to allow.")
    if grid.cell_count > max_cells:
        sizes = " x ".join(str(len(axis.values)) for axis in grid.axes)
        raise ExperimentError(
            f"The grid has {grid.cell_count} cells ({sizes}), over the limit of {max_cells}; "
            "reduce the grid or raise --max-cells."
        )
    if not 1 <= limit <= ARRAY_LIMIT_MAX:
        raise ExperimentError(
            f"--slurm-array-limit must be 1 to {ARRAY_LIMIT_MAX} cells running at once, got "
            f"{limit}. Choose a number in that range."
        )
    bindings = parse_bindings(list(args.bind))
    out = bindings["out"]
    run_id = validate_run_id(str(args.run_id) if args.run_id else default_grid_run_id())
    plugin = None if "manifest" in bindings else grid.experiment.model.plugin
    manifest = resolve_manifest(plugin, manifest=bindings.get("manifest"))
    paths = _checkpoint_paths(list(args.checkpoint), grid)
    options = _checkpoint_options(grid, manifest, paths, bindings)
    base_key = grid.experiment.model.key
    refs = {key: _checkpoint_ref(path) for key, path in paths.items() if key != base_key}
    cells = expand(grid, run_id, refs)
    slurm = {key: getattr(args, key) for key in _SLURM_KEYS}
    notes: list[str] = []
    diffs: dict[str, Diff | None] = {}
    warnings = io.StringIO()
    plans: list[SlurmPlan] = []
    tasks: list[ArrayTask] = []
    # Each task's model's transient artefacts stay out of the copy home, as in its own job.
    transient: list[tuple[str, str]] = []
    first: tuple[argparse.Namespace, Manifest, RunOptions] | None = None
    scenes = None
    try:
        for cell in cells:
            key = cell.experiment.model.key
            cell_bindings = dict(bindings)
            if key in paths:
                cell_bindings[f"option-{options[key]}"] = paths[key]
            argv = model_run_argv(
                cell.experiment, cell_bindings, run_id=cell.run_id, options=args.option, slurm=slurm
            )
            run_args = run_arguments(argv)
            with contextlib.redirect_stderr(warnings):  # a warning once, not once per cell
                cell_manifest, cell_options = prepare_run(run_args)
            found = check_bound(cell.experiment, cell_manifest, cell_options, bindings["scenes"])
            notes += [note for note in found if note not in notes]
            if key not in diffs:  # the cells of one model share its config and checkpoint
                diffs[key] = _checked_model(grid, cell, cell_manifest, cell_options)
            if scenes is None:
                scenes = plan_scenes(Path(run_args.scenes), cell_options.scene_ids)
            spec = select_model(cell_manifest, key)
            if grid.has_model_axis and len(model_closure(cell_manifest, spec, cell_options)) > 1:
                raise ExperimentError(
                    f"Model {key} needs other models to run first, and the tasks of a job array "
                    "that choose their model run no dependencies. Run it as its own experiment."
                )
            plan = plan_job(run_args, cell_manifest, cell_options, scenes=scenes).plan
            plans.append(plan)
            first = first or (run_args, cell_manifest, cell_options)
            names = spec.outputs.transient_artifacts
            transient += [(key, name) for name in names if (key, name) not in transient]
            argv_task = [f"--model={key}"] if grid.has_model_axis else []
            if cell_options.perturbation is not None:
                # One word: a value that starts with "-" stays the option's value.
                argv_task.append(f"--perturb={cell_options.perturbation.canonical()}")
            own = plan.checkpoints[0][1] if grid.has_model_axis and plan.checkpoints else None
            tasks.append(ArrayTask(cell.run_id, tuple(argv_task), own))
    finally:  # also when a cell is refused: a warning may say why
        for line in dict.fromkeys(warnings.getvalue().splitlines()):
            print(line, file=sys.stderr)
    _check_shared(grid, cells, plans)
    assert first is not None
    first_args, first_manifest, first_options = first
    option = plans[0].checkpoints[0][0] if tasks[0].checkpoint is not None else None
    slowest = max((plan.time for plan in plans), key=clock_seconds)
    array = ArrayJob(
        tuple(tasks),
        min(limit, len(tasks)),
        slowest,
        grid.has_model_axis,
        option,
        tuple(transient),
        "grid",
        tuple((plan.job_spec, plan.job_spec_note) for plan in plans),
    )
    shared_args = argparse.Namespace(**{**vars(first_args), "run_id": run_id})
    shared = replace(first_options, perturbation=None)
    plan = plan_job(shared_args, first_manifest, shared, scenes=scenes, array=array).plan
    submitted = submitted_record(out, run_id, plan)
    limits = array_limits(plan, submitted)
    checked = tuple((key, diff) for key, diff in diffs.items() if diff is not None)
    return GridPlan(
        grid, cells, run_id, out, plan, limits, submitted, manifest, tuple(notes), checked
    )


def _checked_model(
    grid: Grid, cell: GridCell, manifest: Manifest, options: RunOptions
) -> Diff | None:
    """``experiment plan``'s check of the config overrides for the cell's model; with a model
    axis a refusal names the model, because each reads a checkpoint of its own."""
    try:
        return checked_config(cell.experiment, manifest, options)
    except ExperimentError as exc:
        if not grid.has_model_axis:
            raise
        raise ExperimentError(f"Model {cell.experiment.model.key}: {exc}") from None


_SLURM_KEYS = ("slurm_partition", "slurm_gres", "slurm_constraint", "slurm_scratch_template")


def _check_shared(grid: Grid, cells: Sequence[GridCell], plans: Sequence[SlurmPlan]) -> None:
    """Refuse cells one job array cannot carry: another header value, other staged files,
    or a checkpoint taken through another option."""
    first = plans[0]
    for cell, plan in zip(cells[1:], plans[1:], strict=True):
        for field, words in _SHARED:
            here, there = getattr(first, field), getattr(plan, field)
            if here != there:
                shown = "" if isinstance(here, tuple) else f" ({here!r} and {there!r})"
                raise ExperimentError(
                    f"Cells 0 ({cell_label(grid, cells[0])}) and {cell.index} "
                    f"({cell_label(grid, cell)}) need different {words}{shown}, and one job "
                    "array has one header and one list of staged files. Split the grid so that "
                    "the models of each part need the same, and plan each part with its own "
                    "--run-id."
                )
        if [item[0] for item in first.checkpoints] != [item[0] for item in plan.checkpoints]:
            raise ExperimentError(
                f"Cells 0 and {cell.index} do not take a checkpoint through the same option, "
                "and the tasks of one job array stage theirs the same way. Split the grid by "
                "model."
            )


# --- the grid's record --------------------------------------------------------------------


def grid_record_path(out: Path, run_id: str) -> Path:
    return out / f"{validate_run_id(run_id)}{RECORD_SUFFIX}"


def grid_document(planned: GridPlan, record: ArrayRecord) -> dict[str, object]:
    """``<out>/<run-id>.grid.json``. It names no path but the array's files, relative to
    ``out``; each cell has its values (in axis order), run id, model and experiment."""
    cells: list[dict[str, object]] = []
    for cell in planned.cells:
        spec = select_model(planned.manifest, cell.experiment.model.key)
        zoo = spec.zoo
        cells.append(
            {
                "index": cell.index,
                "run_id": cell.run_id,
                "values": list(cell.values),
                "model": {
                    "key": spec.key,
                    "fusion": None if zoo is None else zoo.fusion,
                    "method": None if zoo is None else zoo.method,
                },
                "experiment": cell.experiment.to_json(),
            }
        )
    return {
        "format": RECORD_FORMAT,
        "format_version": RECORD_VERSION,
        "run_id": planned.run_id,
        "experiment": planned.grid.experiment.to_json(),
        "axes": [axis.to_json() for axis in planned.grid.axes],
        "cells": cells,
        "slurm_array": record.to_json(),
    }


def write_grid_record(planned: GridPlan, record: ArrayRecord) -> Path:
    path = grid_record_path(planned.out, planned.run_id)
    text = json.dumps(grid_document(planned, record), indent=2, allow_nan=False) + "\n"
    write_text_atomic(path, text)
    return path


@dataclass(frozen=True)
class GridRecordCell:
    """One cell as the grid's record names it: its run id, its axis values as words, the
    method its model key stands for (``None``: the manifest names none) and its experiment."""

    run_id: str
    label: str
    method: str | None
    experiment: Mapping[str, object]


def read_grid_cells(out: Path, run_id: str) -> tuple[GridRecordCell, ...]:
    """The cells of the grid's record, in order. The record is the user's file: an id that is
    not a cell's of this grid and an experiment block that is not one are refused."""
    path = grid_record_path(out, run_id)
    damaged = ExperimentError(
        f"{path} is not a {RECORD_FORMAT} version {RECORD_VERSION} record; it was changed or "
        "written by something else. Plan the grid again under another --run-id."
    )
    try:
        document: object = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ExperimentError(
            f"No grid record {path}: check --out and --run-id, or plan the grid with "
            "coperceive experiment grid."
        ) from None
    except (OSError, ValueError):
        raise damaged from None
    node: Mapping[str, object] = {}
    if isinstance(document, dict):
        node = cast(Mapping[str, object], document)
    axes, cells = node.get("axes"), node.get("cells")
    version = (node.get("format"), node.get("format_version"))
    if version != (RECORD_FORMAT, RECORD_VERSION) or not isinstance(axes, list):
        raise damaged
    names: list[str] = []
    for item in cast(list[object], axes):
        axis: Mapping[str, object] = {}
        if isinstance(item, dict):
            axis = cast(Mapping[str, object], item)
        agent, sensor = axis.get("agent"), axis.get("sensor")
        names.append(
            GridAxis(
                str(axis.get("name")),
                (),
                agent if isinstance(agent, str) else None,
                sensor if isinstance(sensor, str) else None,
            ).label
        )
    found: list[GridRecordCell] = []
    for item in cast(list[object], cells) if isinstance(cells, list) else [None]:
        cell: Mapping[str, object] = {}
        if isinstance(item, dict):
            cell = cast(Mapping[str, object], item)
        run, raw = cell.get("run_id"), cell.get("values")
        values = cast(list[object], raw) if isinstance(raw, list) else None
        model, experiment = cell.get("model"), cell.get("experiment")
        if not isinstance(run, str) or values is None or len(values) != len(names):
            raise damaged
        if array_run_id(run) != run_id or validate_experiment(experiment):
            raise damaged
        known: Mapping[str, object] = {}
        if isinstance(model, dict):
            known = cast(Mapping[str, object], model)
        method = known.get("method")
        found.append(
            GridRecordCell(
                run,
                ", ".join(f"{name}={value}" for name, value in zip(names, values, strict=True)),
                method if isinstance(method, str) else None,
                cast(Mapping[str, object], experiment),
            )
        )
    return tuple(found)


# --- the commands -------------------------------------------------------------------------


def files_sha256(plan: SlurmPlan) -> str:
    """SHA-256 of the array's script followed by its task map, as ``cat <script> <task map> |
    sha256sum`` prints it: what a reader of the two files read. It covers what they say (paths,
    resources, cells), not the list of staged scene files nor what a checkpoint file holds."""
    assert plan.array is not None
    return hashlib.sha256((plan.script + array_task_map(plan.array)).encode("utf-8")).hexdigest()


def run_grid(args: argparse.Namespace) -> None:
    """``coperceive experiment grid``: plan, print the limits, write; with ``--submit`` ask,
    then submit once and record the job id."""
    if args.yes and not args.submit:
        raise ExperimentError("--yes needs --submit: without --submit nothing is submitted.")
    wanted = args.files_sha256
    if wanted is not None and (not args.submit or _SHA256.fullmatch(wanted) is None):
        raise ExperimentError(
            "--files-sha256 takes the 64 hexadecimal digits that 'cat <script> <task map> | "
            "sha256sum' prints for the files you read, and only with --submit. Correct it, or "
            "leave it out."
        )
    planned = plan_grid(args)
    out, run_id = planned.out, planned.run_id
    if args.submit:
        if planned.submitted is not None:
            raise ExperimentError(
                f"This grid was already submitted as job array {planned.submitted.job_id}; a "
                "second submission would run every cell again. See it with coperceive "
                "experiment grid-status, or plan the grid under another --run-id."
            )
        existing = [cell.run_id for cell in planned.cells if (out / cell.run_id).exists()]
        if existing:
            raise ExperimentError(
                f"{out / existing[0]} exists: a submitted grid always starts new runs and never "
                "writes over one. Choose another --run-id, or leave it out for a new one."
            )
        if wanted is not None and wanted != files_sha256(planned.plan):
            raise ExperimentError(
                "Nothing was submitted: the job script or the task map planned now is not the "
                "one you read. Something they are planned from changed since then, for example "
                "the plugin's manifest or the prepared scenes. Run the command without "
                "--submit, read the new files, then submit those."
            )
        if not args.yes and not sys.stdin.isatty():
            raise ExperimentError(
                "Nothing was submitted. experiment grid --submit asks before it submits and "
                "this is not a terminal: read the limits and the job script, then run the "
                "command again with --yes."
            )
    for line in planned.limits.lines():
        print(line)
    sizes = " x ".join(str(len(axis.values)) for axis in planned.grid.axes)
    base = planned.grid.experiment.id
    print(f"grid {run_id}: base experiment {base}, {len(planned.cells)} cells ({sizes})")
    for cell in planned.cells:
        print(f"cell {cell.index}: {cell.run_id} {cell_label(planned.grid, cell)}")
    for note in planned.notes:
        print(f"note: {note}")
    for key, diff in planned.diffs:
        if planned.grid.has_model_axis:
            print(f"model {key}:")
        print("\n".join(diff_lines(diff)))
    record = record_for(planned.plan, run_id)
    script = out / record.script
    if planned.submitted is None:
        write_plan_files(planned.plan, out, run_id)
        write_array_record(out, run_id, record)
        write_grid_record(planned, record)
    done = "wrote" if planned.submitted is None else "kept"
    for path in (script, out / record.task_map, record_path(out, run_id)):
        print(f"{done} {path}")
    print(f"{done} {grid_record_path(out, run_id)}")
    print(script.read_text(encoding="utf-8"), end="")
    if planned.submitted is None and planned.plan.array is not None:
        print("\n".join(jobs_lines(out, run_id, planned.plan.array)))
    status = f"coperceive experiment grid-status --out {shlex.quote(str(out))} --run-id {run_id}"
    if args.submit:
        command = shlex.join(["sbatch", str(script.resolve())])
        if not confirmed(command, bool(args.yes)):
            raise ExperimentError("Nothing was submitted.")
        # The id is on the screen before the record is written (submit_array).
        job_id = submit_array(out, run_id, planned.plan, _announce)
        try:
            write_grid_record(planned, replace(record, job_id=job_id))
        except OSError as error:
            raise ExperimentError(
                f"Job array {job_id} was submitted and its id is in {record_path(out, run_id)}, "
                f"but {grid_record_path(out, run_id)} could not be updated ({error}). "
                "grid-status reads the job id from the array's record, so it still works."
            ) from None
        print(f"submitted 1 job array for {len(planned.cells)} cells; see it with {status}")
    elif planned.submitted is not None:
        print(f"already submitted as job array {planned.submitted.job_id}; see it with {status}")
    else:
        print(f"emitted 1 job array for {len(planned.cells)} cells; no job submitted")


def _announce(job_id: str) -> None:
    print(f"job {job_id}", flush=True)


def grid_array_status(out: Path, run_id: str, job_id: str | None = None) -> ArrayStatus:
    """The scheduler's state of every cell of the grid. ``job_id`` is the array's job number
    as given on the command line, for a grid whose script was submitted by hand."""
    cells = read_grid_cells(out, run_id)
    # The array's own messages name the sweep command; a grid's name the grid command.
    check_no_open_submission(out, run_id)
    record = read_array_record(out, run_id)
    if record is None:
        raise ExperimentError(
            f"The grid {run_id!r} under {out} has no job array record "
            f"({record_path(out, run_id)}). Plan the grid again with the same coperceive "
            "experiment grid command, or check --out and --run-id."
        )
    other = job_id is not None and record.job_id not in (None, job_id)
    if job_id is not None and (other or not _JOB_ID.fullmatch(job_id)):
        known = "" if record.job_id is None else f"; the grid's record says {record.job_id}"
        raise ExperimentError(
            f"--job-id {job_id} is not the job number of this grid's array{known}. Give the "
            "number sbatch printed, digits only, or leave it out when the record has it."
        )
    if record.job_id is None and job_id is None:
        raise ExperimentError(
            f"The grid {run_id!r} under {out} was written but not submitted, so the scheduler "
            "has nothing to report. Submit it by running the same coperceive experiment grid "
            "command with --submit. If you submitted its script by hand, experiment fetch takes "
            "the number sbatch printed as --job-id."
        )
    status = array_status(out, run_id, job_id=job_id)
    if [cell.run_id for cell in cells] != [cell.run_id for cell in status.cells]:
        raise ExperimentError(
            f"{grid_record_path(out, run_id)} does not name the tasks of the job array in "
            f"{out / SLURM_DIR}, so the two belong to different grids. Plan the grid again "
            "under another --run-id."
        )
    return status


def grid_status(args: argparse.Namespace) -> None:
    """``coperceive experiment grid-status``: the scheduler's state of every cell."""
    out = Path(args.out).expanduser()
    run_id = validate_run_id(str(args.run_id))
    lines = list(grid_array_status(out, run_id).lines())
    for position, cell in enumerate(read_grid_cells(out, run_id), start=1):
        lines[position] = f"{lines[position]}; {cell.label}"
    for line in lines:
        print(line)


__all__ = [
    "AGENT_FIELDS",
    "AXIS_NAMES",
    "FAULT_FIELDS",
    "GRID_FORMAT",
    "RECORD_FORMAT",
    "REFUSED_AXES",
    "Grid",
    "GridAxis",
    "GridCell",
    "GridPlan",
    "GridRecordCell",
    "cell_experiment",
    "expand",
    "files_sha256",
    "grid_array_status",
    "grid_document",
    "grid_status",
    "load_grid",
    "parse_grid",
    "plan_grid",
    "read_grid",
    "read_grid_cells",
    "run_grid",
]
