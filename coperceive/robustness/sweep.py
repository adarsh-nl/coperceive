# SPDX-License-Identifier: Apache-2.0
"""``coperceive robustness sweep``: a grid of seeded perturbations of one model and split.

A sweep is a cartesian grid of perturbation axes (``pose_noise_xy: [0, 0.2, 0.5]``)
crossed with a list of seeds. An axis may also be one field of one named agent's
faults (``agents: {car-2: {pose_offset_x: [0, 0.5]}}``, version 2 of the fault spec).
Every cell is one ``coperceive model run --perturb``
of the same model over the same scenes, followed by the evaluation of that run
under every eval config; the mAP of a cell is the pooled AP that ``coperceive eval
report`` prints as its headline (the ``mAP@<t> all`` column of ``metrics.json``).

Cells are the product of the axes and the seeds, generated in a fixed order: the
axes in the canonical perturbation order, then the per-agent axes by agent id and
field, the values ascending, the seeds ascending. A per-agent value of 0 is no fault,
so a cell whose per-agent values are all 0 is a version 1 spec with its version 1
text and run id. The run id of a cell is deterministic from the manifest digest, the
model, the full spec and every option that changes the predictions, so re-running
the same sweep reuses the same run directories: the scenes are skipped, and with
``--force`` they are written again, from the per-scene cache where it can answer (only
while the checkpoint file the run recorded is still in its place) and by the model
otherwise. The run id does not depend on the eval configs, so the same cells are scored again
when only those change; a cell scored without ``--preset`` keeps no
``evaluation.json`` from an earlier scoring, since that record would describe
metrics it did not write.

``sweep.json`` (format ``coperceive-robustness-sweep``, schema
``docs/spec/robustness-sweep.schema.json``) holds, with no wall-clock timestamp so
the same command writes the same bytes. It is version 1, and version 2 only for a grid
with a per-agent axis, whose axes, cells and charts name the agent:

* ``preset`` -- only for ``--preset``: the id and hash of the evaluation preset every
  cell was scored under (each cell's own ``metrics.json`` and ``evaluation.json`` record
  it as ``coperceive eval run --preset`` does);
* ``cells`` -- one per (perturbation combination, seed) with the full spec, its
  canonical text, the run id and the mAP of every eval config;
* ``aggregates`` -- one per perturbation combination, mean, sample standard
  deviation and count over the seeds;
* ``charts`` -- for every swept axis except ``max_agents``, the points of mAP
  against that axis with every *other* swept axis at its neutral value 0, plus
  the all-neutral baseline. ``max_agents`` is excluded because 0 is outside its
  valid range; a grid that sweeps it produces no neutral slice for the others;
* ``slurm_array`` -- only when a Slurm job array for exactly these cells was emitted under
  the same ``--out`` and run id: the record of that array (``coperceive.robustness.array``).
  Its job id is there only when ``--submit`` submitted it; the block does not prove that a
  cell ran in the array.

A sweep whose job array is recorded under the same ``--out`` and run id is held to that
record before anything is read or run (``_check_recorded_array``): a cell that is not a task
of the array and would run here (it has no complete run, or ``--force`` writes every cell
again) is refused. The run ids of the array's cells no longer match once the plugin's
manifest file, the model, the scenes or an option has changed, and the sweep would otherwise
run the model again for every one of them. An update of coperceive or of the plugin's code
that leaves the manifest file as it was changes no run id and is not noticed.

``--slurm`` writes job scripts instead of running: one per cell (``emit_slurm``), or with
``--slurm-array`` one job array over the cells (``plan_slurm_array``, ``write_slurm_array``).
"""

from __future__ import annotations

import hashlib
import json
import math
import statistics
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import cast

import yaml

from coperceive.adapters.ingest import coperceive_version
from coperceive.errors import CoperceiveError
from coperceive.evaluation.config import DEFAULT_CONFIG, EvalConfig, config_json
from coperceive.evaluation.evaluate import evaluate_run
from coperceive.evaluation.predictions import BOXES_FILE, PredictionError, check_run_id
from coperceive.evaluation.presets import EvalPreset, get_preset
from coperceive.evaluation.report import aggregate, ap_column, collect
from coperceive.evaluation.requirements import RequirementResult, contradicted
from coperceive.evaluation.scoring import replace_earlier, score_run
from coperceive.model import Scene
from coperceive.models.batch import (
    BatchError,
    BatchReport,
    RunOptions,
    check_stored_scenes,
    run_batch,
    select_agents,
    utc_now,
)
from coperceive.models.faults import fault_ego
from coperceive.models.slurm import (
    ARRAY_LIMIT_MAX,
    ArrayJob,
    ArrayTask,
    PlanFiles,
    SlurmError,
    SlurmPlan,
    clock_seconds,
    plan_sbatch,
    validate_run_id,
    write_plan,
    write_plan_files,
)
from coperceive.models.spec import (
    Manifest,
    ModelSpec,
    check_options,
    manifest_sha256,
    select_model,
)
from coperceive.robustness.apply import check_agents
from coperceive.robustness.array import (
    ArrayLimits,
    ArrayRecord,
    array_limits,
    check_no_open_submission,
    read_array_record,
    read_tasks,
    record_for,
    record_path,
    submit_array,
    submitted_record,
    write_array_record,
)
from coperceive.robustness.repair import RepairError, RepairSelection, activate
from coperceive.robustness.spec import CALIBRATION_AXES, PerturbationError, PerturbationSpec
from coperceive.scene_fingerprint import Fingerprint, fingerprint_once
from coperceive.store import read_scene
from coperceive.viewdata import scene_directories

SWEEP_FILE = "sweep.json"
SWEEP_FORMAT = "coperceive-robustness-sweep"
SWEEP_VERSION = 1
#: The version of a ``sweep.json`` whose grid has a per-agent axis; any other stays at 1.
SWEEP_AGENTS_VERSION = 2
DEFAULT_MAX_CELLS = 64
DEFAULT_ARRAY_LIMIT = 1

#: The perturbation fields a sweep can vary, in the canonical spec order.
AXES: tuple[str, ...] = (
    "latency_frames",
    "latency_ms",
    "packet_loss",
    "pose_noise_xy",
    "pose_noise_yaw",
    "max_agents",
    "agent_dropout",
)
SEED_KEY = "seeds"
AGENTS_KEY = "agents"
#: The per-agent fault fields a sweep can vary for a named agent, in the canonical order.
#: ``sensor_dropout`` is varied per sensor, ``lidar_calibration`` per sensor, part and axis.
AGENT_FIELDS: tuple[str, ...] = (
    "pose_offset_x",
    "pose_offset_y",
    "pose_offset_z",
    "pose_offset_yaw",
    "time_offset_ms",
    "sensor_dropout",
    "lidar_calibration",
)
_CALIBRATION_PARTS = ("offset", "drift_per_s")

UNITS: Mapping[str, str] = {
    "latency_frames": "frames",
    "latency_ms": "ms",
    "packet_loss": "fraction",
    "pose_noise_xy": "m",
    "pose_noise_yaw": "deg",
    "max_agents": "agents",
    "agent_dropout": "fraction",
    "pose_offset_x": "m",
    "pose_offset_y": "m",
    "pose_offset_z": "m",
    "pose_offset_yaw": "deg",
    "time_offset_ms": "ms",
    "sensor_dropout": "fraction",
}

AxisValue = int | float


class SweepError(CoperceiveError):
    """A user error of ``coperceive robustness sweep``."""


# --- the grid -------------------------------------------------------------------------


@dataclass(frozen=True)
class SweepAxis:
    """One varied perturbation field and its ascending values.

    For a field of one named agent's faults, ``agent`` is its id and ``path`` the keys of
    the value inside that agent's block: ``("pose_offset_x",)``, ``("sensor_dropout",
    <sensor>)`` or ``("lidar_calibration", <sensor>, "offset" | "drift_per_s", <axis>)``.
    ``name`` is then the field, ``path[0]``.
    """

    name: str
    values: tuple[AxisValue, ...]
    agent: str | None = None
    path: tuple[str, ...] = ()

    @property
    def key(self) -> str:
        """The axis in a cell's ``values``: the field of a version 1 axis, otherwise the agent
        id and the path as one JSON list (which no field name can be)."""
        if self.agent is None:
            return self.name
        return json.dumps([self.agent, *self.path], ensure_ascii=False)

    @property
    def label(self) -> str:
        """The axis as a progress line names it: the field, or the quoted agent id and path."""
        if self.agent is None:
            return self.name
        return ".".join([json.dumps(self.agent, ensure_ascii=False), *self.path])

    @property
    def unit(self) -> str:
        if self.name != "lidar_calibration":
            return UNITS[self.name]
        unit = "m" if self.path[3] in ("x", "y", "z") else "deg"
        return unit if self.path[2] == "offset" else f"{unit}/s"

    def to_json(self) -> dict[str, object]:
        """The axis in ``sweep.json``: name, unit and values, and for an agent's field the
        agent id and the path."""
        out: dict[str, object] = {"name": self.name, "unit": self.unit, "values": list(self.values)}
        if self.agent is not None:
            out["agent"] = self.agent
            out["path"] = list(self.path)
        return out


@dataclass(frozen=True)
class SweepCell:
    """One point of the grid: the axis values (by ``SweepAxis.key``) and the seed that fixes
    every draw."""

    index: int
    values: Mapping[str, AxisValue]
    spec: PerturbationSpec


@dataclass(frozen=True)
class SweepGrid:
    """The parsed sweep definition: the axes and the seeds crossed with them."""

    axes: tuple[SweepAxis, ...]
    seeds: tuple[int, ...]

    @property
    def combination_count(self) -> int:
        count = 1
        for axis in self.axes:
            count *= len(axis.values)
        return count

    @property
    def cell_count(self) -> int:
        return self.combination_count * len(self.seeds)

    @property
    def has_agent_axes(self) -> bool:
        """Whether an axis is a field of one named agent's faults."""
        return any(axis.agent is not None for axis in self.axes)

    def combinations(self) -> tuple[dict[str, AxisValue], ...]:
        """Every cartesian point of the axes, in the canonical axis order."""
        rows: list[dict[str, AxisValue]] = [{}]
        for axis in self.axes:
            rows = [{**row, axis.key: value} for row in rows for value in axis.values]
        return tuple(rows)

    def cells(self) -> tuple[SweepCell, ...]:
        """Every (combination, seed), combination-major, seeds ascending."""
        cells: list[SweepCell] = []
        index = 0
        for row in self.combinations():
            for seed in self.seeds:
                cells.append(SweepCell(index, dict(row), _spec_for(self.axes, row, seed)))
                index += 1
        return tuple(cells)


def load_grid(text: str) -> SweepGrid:
    """Parse a YAML (or JSON, which is YAML) sweep definition."""
    stripped = text.strip()
    if not stripped:
        raise SweepError("the sweep definition is empty")
    try:
        payload: object = yaml.safe_load(stripped)
    except yaml.YAMLError as error:
        raise SweepError(f"the sweep definition is not YAML: {error}") from None
    return parse_grid(payload)


def parse_grid(payload: object) -> SweepGrid:
    """Validate a decoded sweep definition: a mapping of axes to value lists and seeds."""
    if not isinstance(payload, Mapping):
        raise SweepError(
            "the sweep definition must be a mapping of perturbation axes to value lists, "
            "for example pose_noise_xy: [0, 0.5] with seeds: [0, 1]"
        )
    node = cast(Mapping[object, object], payload)
    known = set(AXES) | {SEED_KEY, AGENTS_KEY}
    unknown = [key for key in node if key not in known]
    if unknown:
        names = ", ".join(AXES + (AGENTS_KEY, SEED_KEY))
        raise SweepError(f"unknown sweep key {str(unknown[0])!r}; sweep keys are {names}")
    axes: list[SweepAxis] = []
    for name in AXES:
        if name in node:
            axes.append(SweepAxis(name, _axis_values(SweepAxis(name, ()), node[name])))
    if AGENTS_KEY in node:
        axes.extend(_agent_axes(node[AGENTS_KEY]))
    if not axes:
        names = ", ".join(AXES)
        raise SweepError(
            f"the sweep definition has no perturbation axes; add at least one of {names}, "
            "or an agents block"
        )
    seeds = _seeds(node.get(SEED_KEY, [0]))
    return SweepGrid(tuple(axes), seeds)


_AGENTS_EXAMPLE = "agents: {'car-2': {pose_offset_x: [0, 0.5]}}"


def _agent_axes(raw: object) -> list[SweepAxis]:
    """The per-agent axes of an ``agents`` block, in the canonical order: agents by id, then
    the fields in ``AGENT_FIELDS`` order, sensors by id, calibration parts and axes in the
    fault spec's order. The order of the YAML does not matter."""
    blocks = _string_keys(raw, "sweep key 'agents'", "agent", _AGENTS_EXAMPLE)
    if not blocks:
        raise SweepError(f"sweep key 'agents' names no agent; for example {_AGENTS_EXAMPLE}")
    axes: list[SweepAxis] = []
    for agent in sorted(blocks):
        where = f"agents {agent!r}"
        block = _string_keys(blocks[agent], where, "fault", _AGENTS_EXAMPLE)
        for name in block:
            if name == "drop":
                raise SweepError(
                    f"{where}: drop cannot be swept, because a sweep axis is a list of numbers. "
                    "To leave the agent out, run the spec with drop once (model run --perturb), "
                    "or vary agent_dropout or max_agents"
                )
            if name not in AGENT_FIELDS:
                raise SweepError(
                    f"{where}: unknown fault {name!r}; the fields a sweep can vary are "
                    + ", ".join(AGENT_FIELDS)
                )
        if not block:
            raise SweepError(f"{where} has no fault to vary; for example {_AGENTS_EXAMPLE}")
        for name in AGENT_FIELDS:
            if name in block:
                for path, values in _leaves(name, block[name], where):
                    template = SweepAxis(name, (), agent, path)
                    axes.append(replace(template, values=_axis_values(template, values)))
    return axes


def _leaves(name: str, raw: object, where: str) -> list[tuple[tuple[str, ...], object]]:
    """Each value list under one field of an agent's block, with its path from the field."""
    if name == "sensor_dropout":
        example = f"{name}: {{lidar: [0, 0.5]}}"
        sensors = _string_keys(raw, f"{where} {name}", "sensor", example)
        out = [((name, sensor), sensors[sensor]) for sensor in sorted(sensors)]
    elif name == "lidar_calibration":
        example = f"{name}: {{lidar: {{offset: {{yaw: [0, 1]}}}}}}"
        sensors = _string_keys(raw, f"{where} {name}", "sensor", example)
        out = [
            leaf
            for sensor in sorted(sensors)
            for leaf in _calibration_leaves(sensors[sensor], f"{where} {name} {sensor!r}", sensor)
        ]
    else:
        return [((name,), raw)]
    if not out:
        raise SweepError(f"{where} {name} has no value list; for example {example}")
    return out


def _calibration_leaves(
    raw: object, where: str, sensor: str
) -> list[tuple[tuple[str, ...], object]]:
    """The value lists of one LiDAR's calibration block: part, then axis, in the spec's order."""
    example = "lidar_calibration: {lidar: {offset: {yaw: [0, 1]}}}"
    parts = _string_keys(raw, where, "part", example)
    for part in parts:
        if part not in _CALIBRATION_PARTS:
            raise SweepError(f"{where}: unknown key {part!r}; use offset and drift_per_s")
    out: list[tuple[tuple[str, ...], object]] = []
    for part in _CALIBRATION_PARTS:
        if part not in parts:
            continue
        components = _string_keys(parts[part], f"{where} {part}", "axis", example)
        for component in components:
            if component not in CALIBRATION_AXES:
                raise SweepError(
                    f"{where} {part}: unknown key {component!r}; use x, y, z (metres) and "
                    "roll, pitch, yaw (degrees)"
                )
        out.extend(
            (("lidar_calibration", sensor, part, component), components[component])
            for component in CALIBRATION_AXES
            if component in components
        )
    return out


#: What a key that is not text was read as, in the words of the refusal.
_YAML_READS: dict[type[object], str] = {
    bool: "true or false",
    int: "a number",
    float: "a number",
    type(None): "null",
}


def _string_keys(raw: object, where: str, kind: str, example: str) -> dict[str, object]:
    """A mapping whose keys are ids or names. A key YAML reads as something other than text
    (``641`` a number, ``0641`` the octal number 417, ``on`` true) is refused. The message does
    not echo the value YAML made of it, because that is not what was typed."""
    if not isinstance(raw, Mapping):
        raise SweepError(f"{where} must be a mapping; for example {example}")
    out: dict[str, object] = {}
    for key, value in cast(Mapping[object, object], raw).items():
        if not isinstance(key, str):
            article = "an" if kind[0] in "aeiou" else "a"
            read = _YAML_READS.get(type(key), type(key).__name__)
            advice = (
                "exactly as the scene has it, for example '641': rather than 641:"
                if kind in ("agent", "sensor")
                else "exactly as the field is named"
            )
            raise SweepError(
                f"{where}: {article} {kind} is not text (YAML reads it as {read}); write the "
                f"{kind} in quotes {advice}"
            )
        if key == "":
            raise SweepError(f"{where} has an empty {kind}; use the id from the scene")
        out[key] = value
    return out


def check_cell_limit(grid: SweepGrid, max_cells: int) -> None:
    """Refuse a grid whose runs exceed ``max_cells``, naming the count and its factors."""
    if max_cells < 1:
        raise SweepError("--max-cells must be an integer of at least 1")
    count = grid.cell_count
    if count > max_cells:
        combinations = _count_label(grid.combination_count, "perturbation combination")
        seeds = _count_label(len(grid.seeds), "seed")
        raise SweepError(
            f"the sweep has {count} cells ({combinations} x {seeds}), over the limit of "
            f"{max_cells}; reduce the grid or raise it with --max-cells"
        )


def _axis_values(axis: SweepAxis, raw: object) -> tuple[AxisValue, ...]:
    """The ascending values of ``axis`` (its ``values`` are not read), each one checked by
    the fault spec on its own."""
    name = _axis_name(axis)
    if isinstance(raw, (str, bytes)) or not isinstance(raw, Sequence):
        example = f"{axis.name}: [0, 1]" if axis.agent is None else _AGENTS_EXAMPLE
        raise SweepError(f"sweep axis {name} must be a list of numbers, for example {example}")
    values: list[AxisValue] = []
    for item in cast(Sequence[object], raw):
        value = _axis_value(axis, item)
        if any(value == seen for seen in values):
            raise SweepError(f"sweep axis {name} repeats the value {value!r}")
        values.append(value)
    if not values:
        raise SweepError(f"sweep axis {name} has no values")
    return tuple(sorted(values, key=float))


def _axis_value(axis: SweepAxis, raw: object) -> AxisValue:
    name = _axis_name(axis)
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise SweepError(f"sweep axis {name} value {raw!r} is not a number")
    try:
        spec = PerturbationSpec.from_json(_spec_payload(((axis, raw),), 0))
    except PerturbationError as error:
        raise SweepError(f"sweep axis {name} value {raw!r}: {error}") from None
    # The spec keeps a per-agent value as a float (and drops it when it is 0).
    value = getattr(spec, axis.name) if axis.agent is None else float(raw) + 0.0
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SweepError(f"sweep axis {name} value {raw!r} is not a number")
    if not math.isfinite(float(value)):
        raise SweepError(f"sweep axis {name} value {raw!r} is not finite")
    return value


def _axis_name(axis: SweepAxis) -> str:
    return repr(axis.name) if axis.agent is None else axis.label


def _seeds(raw: object) -> tuple[int, ...]:
    if isinstance(raw, (str, bytes)) or not isinstance(raw, Sequence):
        raise SweepError("sweep seeds must be a list of integers, for example seeds: [0, 1, 2]")
    items = cast(Sequence[object], raw)
    if not items:
        raise SweepError("sweep seeds has no values")
    seeds: list[int] = []
    for item in items:
        if isinstance(item, bool) or not isinstance(item, int):
            raise SweepError(f"sweep seed {item!r} is not an integer")
        if item < 0:
            raise SweepError(f"sweep seed {item} is negative")
        if item in seeds:
            raise SweepError(f"sweep seed {item} is repeated")
        seeds.append(item)
    return tuple(sorted(seeds))


def _spec_for(
    axes: Sequence[SweepAxis], values: Mapping[str, AxisValue], seed: int
) -> PerturbationSpec:
    pairs = tuple((axis, values[axis.key]) for axis in axes if axis.key in values)
    try:
        return PerturbationSpec.from_json(_spec_payload(pairs, seed))
    except PerturbationError as error:  # the values were validated with a seed of 0
        raise SweepError(f"perturbation for seed {seed}: {error}") from None


def _spec_payload(pairs: Sequence[tuple[SweepAxis, object]], seed: int) -> dict[str, object]:
    """The fault spec object of one point of the grid: the version 1 fields by name, and each
    per-agent value at its path in its agent's block. A per-agent value of 0 is no fault, so
    the spec drops it, and a spec left without a per-agent fault is a version 1 spec."""
    payload: dict[str, object] = {"seed": seed}
    agents: dict[str, object] = {}
    for axis, value in pairs:
        if axis.agent is None:
            payload[axis.name] = value
            continue
        block = agents.setdefault(axis.agent, {})
        for step in axis.path[:-1]:
            block = cast(dict[str, object], block).setdefault(step, {})
        cast(dict[str, object], block)[axis.path[-1]] = value
    if agents:
        payload[AGENTS_KEY] = agents
    return payload


# --- the run --------------------------------------------------------------------------


@dataclass(frozen=True)
class EvalChoice:
    """One eval config of the sweep: the name it is recorded under and the config.

    ``preset`` is set for ``--preset``: the config is then the evaluation preset's, and
    every cell records the preset as ``eval run --preset`` does."""

    name: str
    config: EvalConfig
    path: str | None = None
    preset: EvalPreset | None = None


@dataclass(frozen=True)
class SlurmSettings:
    """The site values ``--slurm`` needs, the same ones ``model run --slurm`` takes."""

    python: Path
    logs_dir: Path
    results_dir: Path
    partition: str
    scratch_template: str
    # The sweep's own GPU request and node features, as `model run --slurm-gres` and
    # `--slurm-constraint`; None leaves the manifest's values.
    gres: str | None = None
    constraint: str | None = None
    # None: one script per cell. A number: one job array, that many cells running at once.
    array_limit: int | None = None


@dataclass(frozen=True)
class SweepOptions:
    """Everything one sweep run needs; the CLI fills it from its arguments."""

    manifest: Manifest
    scenes: Path
    out: Path
    run_id: str
    grid: SweepGrid
    evals: tuple[EvalChoice, ...]
    model: str | None = None
    scene_ids: tuple[str, ...] | None = None
    agent_ids: tuple[str, ...] | None = None
    source: str | None = None
    raw_root: Path | None = None
    media_roots: tuple[Path, ...] = ()
    options: Mapping[str, str] = field(default_factory=lambda: {})
    frame_timeout_s: float | None = None
    run_timeout_s: float | None = None
    cache: bool = True
    hash_inputs: bool = False
    work_dir: Path | None = None
    force: bool = False
    max_cells: int = DEFAULT_MAX_CELLS
    slurm: SlurmSettings | None = None
    # The plugin's interpreter for every cell, as `model run --plugin-python`; None: the
    # manifest's environment.
    plugin_python: Path | None = None
    # ``--repair``: every cell's faulted poses go through this method first.
    repair: RepairSelection | None = None
    # ``--score-only``: refuse unless every cell has a complete run, so that no model runs.
    score_only: bool = False


@dataclass(frozen=True)
class EvalResult:
    """The mAP of one cell under one eval config, in the same shape for every cell."""

    criterion: str
    thresholds: tuple[float, ...]
    display_threshold: float
    maps: Mapping[str, float | None]  # the metrics.json field name -> pooled mAP

    @property
    def display_field(self) -> str:
        return ap_column(self.display_threshold)

    @property
    def display_value(self) -> float | None:
        return self.maps[self.display_field]


@dataclass(frozen=True)
class SweepCellResult:
    """One cell: its run id, the batch report and the mAP per eval config, and under an
    evaluation preset one result per requirement the preset declares."""

    cell: SweepCell
    run_id: str
    report: BatchReport
    evaluations: Mapping[str, EvalResult]
    requirements: tuple[RequirementResult, ...] = ()


@dataclass(frozen=True)
class Stats:
    """Mean, sample standard deviation and count over the seeds of one combination."""

    mean: float | None
    std: float | None
    n: int

    def to_json(self) -> dict[str, object]:
        return {"mean": self.mean, "std": self.std, "n": self.n}


@dataclass(frozen=True)
class SweepAggregate:
    """One perturbation combination: the stats over its seeds per eval config."""

    index: int
    values: Mapping[str, AxisValue]
    evaluations: Mapping[str, Mapping[str, Stats]]


@dataclass(frozen=True)
class SweepResult:
    """What a sweep wrote, plus the per-cell reports the tests and the CLI inspect."""

    document: Mapping[str, object]
    cells: tuple[SweepCellResult, ...]
    aggregates: tuple[SweepAggregate, ...]
    path: Path


def run_sweep(
    options: SweepOptions,
    *,
    progress: Callable[[str], None] | None = None,
    warn: Callable[[str], None] | None = None,
) -> SweepResult:
    """Run every cell, evaluate it, and write ``<out>/sweep.json``. ``warn`` gets one line
    before the first cell when cells of a recorded job array are about to run here: their
    runs are not complete, or ``options.force`` writes them again."""
    fingerprint = fingerprint_once()
    if options.score_only:
        check_scorable(options, fingerprint)
    model = _prepare(options)
    _check_no_open_array(options)
    cells = options.grid.cells()
    warning = _check_recorded_array(options, model, cells)
    if warning is not None and warn is not None:
        warn(warning)
    _check_agent_axes(options, model, _scenes_without_points(options), "Nothing was run.")
    if not options.force and not options.score_only:
        _check_cell_scenes(options, model, cells, fingerprint, "Nothing was run:")
    options.out.mkdir(parents=True, exist_ok=True)
    created_utc = utc_now()
    results: list[SweepCellResult] = []
    for cell in cells:
        run_id = run_id_for(options, model, cell.spec)
        cell_options = _run_options(options, model, cell.spec, run_id)
        report = run_batch(
            options.manifest,
            options.scenes,
            options.out,
            run_id,
            cell_options,
            created_utc=created_utc,
            fingerprint=fingerprint,
            unrecorded_ok=options.score_only,
        )
        if report.exit_code != 0:
            raise SweepError(
                f"cell {cell.index} ({cell.spec.canonical()}) run {run_id} failed: "
                f"{report.status}: {report.reason}"
            )
        evaluations, requirements = _evaluate_cell(options, run_id, fingerprint)
        result = SweepCellResult(cell, run_id, report, evaluations, requirements)
        results.append(result)
        if progress is not None:
            progress(_progress_line(result, len(cells), options))
    aggregates = _aggregates(options, tuple(results))
    document = _document(options, model, tuple(results), aggregates)
    array = _array_block(options, [result.run_id for result in results])
    if array is not None:
        document["slurm_array"] = array
    path = options.out / SWEEP_FILE
    _write_json(path, document)
    return SweepResult(document, tuple(results), aggregates, path)


def _check_agent_axes(
    options: SweepOptions, model: ModelSpec, scenes: Iterable[Scene], refusal: str
) -> None:
    """Refuse a per-agent axis that a selected scene cannot honour, whatever its values, before
    the first cell runs or the first script is written. Each cell's run checks its own spec,
    but a per-agent value of 0 is no fault: a cell whose per-agent values are all 0 has no
    per-agent block, and an axis whose only value is 0 is in no cell's spec at all. So the
    check uses one spec that sets every per-agent axis to 1 (a valid value of every per-agent
    field) and therefore names every agent and sensor of the grid. The ego is the one a
    faulted run of the model leaves untouched (``fault_ego``)."""
    pairs = [(axis, 1.0) for axis in options.grid.axes if axis.agent is not None]
    if not pairs:
        return
    try:
        every_axis = PerturbationSpec.from_json(_spec_payload(pairs, 0))
        effective = check_options(model, options.options)
        for scene in scenes:
            agent_ids = select_agents(scene, model, options.agent_ids)
            ego = fault_ego(scene, model, agent_ids, effective)
            if ego is not None:
                check_agents(scene, every_axis, ego)
    except CoperceiveError as error:
        raise SweepError(f"{refusal} {error}") from None


def _scenes_without_points(options: SweepOptions) -> Iterator[Scene]:
    """The selected scenes, read one at a time without their sweeps."""
    directories = _scene_directories(options.scenes, options.scene_ids)
    for scene_id in _selected(directories, options.scene_ids):
        yield read_scene(directories[scene_id], points=False)


def _check_no_open_array(options: SweepOptions) -> None:
    """Refuse to score while a submission of this run id's job array was started and did not
    finish (``check_no_open_submission``): a job may be queued whose id is in no record, and
    the scoring run would run the model here for every cell whose run is not home yet. A run
    id that a Slurm job cannot take has no array, so there is nothing to look for."""
    try:
        validate_run_id(options.run_id)
    except SlurmError:
        return
    try:
        check_no_open_submission(options.out, options.run_id)
    except SlurmError as error:
        raise SweepError(f"Nothing was scored. {error}") from None


def check_scorable(options: SweepOptions, fingerprint: Fingerprint | None = None) -> int:
    """``--score-only``: refuse unless every cell has a complete run under ``--out``, so that
    scoring never starts the model; returns the number of cells. A cell the recorded array does
    not know is refused first, with what differs (``_check_recorded_array``), and one with a
    scene that was prepared again since is refused last (``_check_cell_scenes``)."""
    if options.force:
        raise SweepError(
            "--score-only and --force cannot be used together: --force runs the model again for "
            "every cell. Leave out --force to score the runs that are there."
        )
    model = _prepare(options)
    _check_no_open_array(options)
    cells = options.grid.cells()
    _check_recorded_array(options, model, cells)
    missing = _to_run(options, model, cells)
    if missing:
        cell, run_id = missing[0]
        raise SweepError(
            f"Nothing was scored. {len(missing)} of the {_count_label(len(cells), 'cell')} have "
            f"no complete run under {options.out}, the first is cell {cell.index} ({run_id}), "
            "and --score-only never runs the model. Wait until every task of the job array is "
            "completed (coperceive robustness status) and score again. For a task that failed, "
            "leave out --score-only and --slurm: the command then runs the model for the "
            "missing cells on the machine it is started on."
        )
    way_out = (
        "--score-only never runs the model: leave it out, and --slurm too, and add --force. The "
        "command then runs the model again on the machine it is started on."
    )
    fingerprint = fingerprint or fingerprint_once()
    _check_cell_scenes(options, model, cells, fingerprint, "Nothing was scored:", way_out)
    return len(cells)


def _check_cell_scenes(
    options: SweepOptions,
    model: ModelSpec,
    cells: Sequence[SweepCell],
    fingerprint: Fingerprint,
    refusal: str,
    way_out: str | None = None,
) -> None:
    """Refuse the sweep when a finished scene of any cell was prepared again after its boxes
    were computed: ``run_batch`` makes the same check, but only when the cell's turn comes.
    ``--score-only`` takes boxes that do not say from what they were computed, as ``eval run``
    does: it keeps no boxes beside new ones."""
    directories = _scene_directories(options.scenes, options.scene_ids)
    scenes = {name: directories[name] for name in _selected(directories, options.scene_ids)}
    try:
        for cell in cells:
            run_dir = options.out / run_id_for(options, model, cell.spec)
            check_stored_scenes(
                run_dir, scenes, fingerprint, way_out, unrecorded_ok=options.score_only
            )
    except (BatchError, PredictionError) as error:
        raise SweepError(f"{refusal} {error}") from None


def _check_job_scenes(options: SweepOptions, run_ids: Iterable[str]) -> None:
    """``_check_cell_scenes`` for the jobs of the cells, before a script is written: without
    ``--force`` each one goes on with its cell's run folder."""
    if options.force:
        return
    directories = _scene_directories(options.scenes, options.scene_ids)
    scenes = {name: directories[name] for name in _selected(directories, options.scene_ids)}
    fingerprint = fingerprint_once()
    way_out = "Use --force to compute these scenes again, or choose another --run-id"
    try:
        for run_id in run_ids:
            check_stored_scenes(options.out / run_id, scenes, fingerprint, way_out)
    except (BatchError, PredictionError) as error:
        raise SweepError(f"No script was written: {error}") from None


def _to_run(
    options: SweepOptions, model: ModelSpec, cells: Sequence[SweepCell]
) -> list[tuple[SweepCell, str]]:
    """The cells the model would run for, with their run ids: the test ``run_batch`` makes for
    each scene, which it skips when its boxes are there, unless forced."""
    directories = _scene_directories(options.scenes, options.scene_ids)
    scene_ids = _selected(directories, options.scene_ids)
    planned = [(cell, run_id_for(options, model, cell.spec)) for cell in cells]
    return [
        (cell, run_id)
        for cell, run_id in planned
        if options.force
        or not all((options.out / run_id / name / BOXES_FILE).is_file() for name in scene_ids)
    ]


def _check_recorded_array(
    options: SweepOptions, model: ModelSpec, cells: Sequence[SweepCell]
) -> str | None:
    """Hold the cells the model would run here to the job array recorded for this run id.

    Those are the cells without a complete run, and with ``--force`` every cell: the cache
    cannot be counted on for a run that a task brought home, because its ``run.json`` names a
    staged checkpoint in the job's scratch folder, which is gone. The other cells are scored
    whatever the record says, which is how a grid submitted row by row is scored as one sweep.
    When a cell that would run is not a task of the array the sweep is refused, with what the
    record shows to be different. When all of them are its tasks the sweep goes on, as it
    always did, and the returned line says so. Without a record there is nothing to hold to."""
    try:
        validate_run_id(options.run_id)
    except SlurmError:
        return None  # no Slurm job, so no array, can have this run id
    to_run = _to_run(options, model, cells)
    if not to_run:
        return None
    try:
        record = read_array_record(options.out, options.run_id)
        if record is None:
            return None
        tasks = read_tasks(options.out, record)
    except SlurmError as error:
        raise SweepError(f"Nothing was run or scored. {error}") from None
    ours = {task.run_id for task in tasks}
    strange = [cell for cell, run_id in to_run if run_id not in ours]
    where = record_path(options.out, options.run_id)
    total = _count_label(len(cells), "cell")
    if not strange:
        if options.force:
            begin = (
                f"--force writes the {total} of this command again under {options.out}, and the "
                "model runs on this machine now for every scene the cache cannot answer. To only "
                "score the runs that are complete, stop this command and leave out --force."
            )
        else:
            begin = (
                f"{len(to_run)} of the {total} of this command have no complete run under "
                f"{options.out}, so the model runs for them on this machine now."
            )
        return (
            f"{begin} They are tasks of the job array recorded in {where}: if one of them is "
            "still waiting or running, stop this command and run it again when the array has "
            "ended."
        )
    if options.force:
        why = (
            f"are not its tasks. --force writes every cell again under {options.out}, so the "
            "model would run on this machine for every scene the cache cannot answer."
        )
        score = "leave out --force and run the sweep as the array was written"
    else:
        why = (
            f"are not its tasks and have no complete run under {options.out}: the model would "
            "run for them on this machine."
        )
        score = "run the sweep as the array was written"
    differences = _differences(record, _made_from(options, model), tasks, strange)
    raise SweepError(
        f"Nothing was run or scored. A job array is recorded for run id {options.run_id!r} in "
        f"{where}, and {len(strange)} of the {total} of this command {why} What differs from "
        f"the array: {'; '.join(differences)}. To score the array's cells, {score}: the same "
        "coperceive, plugin manifest, definition and options. For a new sweep, choose another "
        f"--run-id. To run these cells here under this run id, delete {where} once no task of "
        "the array is waiting or running, and run the command again."
    )


def _differences(
    record: ArrayRecord,
    now: Mapping[str, str],
    tasks: Sequence[ArrayTask],
    strange: Sequence[SweepCell],
) -> list[str]:
    """What the array's record and task map show to be different for ``strange``, the cells
    that are not its tasks. Only what the two hold is said: a cause they do not hold is named
    as not recorded."""
    known = {task.argv for task in tasks}
    new = [cell for cell in strange if _task_argv(cell) not in known]
    out: list[str] = []
    if new:
        more = "" if len(new) == 1 else f" (and {len(new) - 1} more such cells)"
        out.append(f"no task has the fault values {new[0].spec.canonical()}{more}")
    before = record.made_from
    if before is None:
        # The run id of a cell whose fault values are the array's differs for another reason.
        others = len(strange) - len(new)
        if not new:
            out.append(
                "the manifest, the model, the scenes or another option (the fault values are "
                "the array's, and the record does not say which of the others changed)"
            )
        elif others:
            has = "cell has" if others == 1 else "cells have"
            out.append(
                f"the manifest, the model, the scenes or another option (the other {others} "
                f"{has} fault values of the array, and the record does not say which of these "
                "changed)"
            )
        else:
            out.append(
                "perhaps more (the record does not say whether the manifest, the model, the "
                "scenes or another option changed too)"
            )
        return out
    for name in sorted(set(before) | set(now)):
        then, current = before.get(name), now.get(name)
        if then == current:
            continue
        if name == VERSION_KEY:
            out.append(f"coperceive (version {then} for the array, {current} now)")
        elif name == "manifest_sha256":
            out.append(
                f"the plugin's manifest file (sha256 {(then or 'none')[:12]} for the array, "
                f"{(current or 'none')[:12]} now)"
            )
        else:
            out.append(_INPUT_WORDS.get(name, name))
    return out or ["nothing the record holds, yet the run ids are other ones"]


def emit_slurm(options: SweepOptions) -> tuple[Path, ...]:
    """Write one sbatch per cell under ``<out>/.slurm/``; nothing is submitted.

    Each script is the existing ``model run --slurm`` plan for that cell's spec, so it
    stages exactly the scene files the scenes need to the profile's scratch, runs the
    same ``model run --perturb`` there, and copies the run home before the trap wipes
    the scratch; results never live in the scratch. The sweep writes ``sweep.json``
    when it is run again without ``--slurm`` once the jobs have copied their runs home.
    """
    return tuple(files.script for files in emit_slurm_files(options))


def emit_slurm_files(options: SweepOptions) -> tuple[PlanFiles, ...]:
    """``emit_slurm``, saying for each cell what was written: its script, and its job spec
    (``<run_id>.job.json``, as for any ``model run --slurm`` plan) or the one line that
    says why that cell has none."""
    model, scenes = _prepare_slurm(options)
    # Every cell is planned before a file is written, so a cell its scenes refuse (a
    # per-agent fault of an agent or a sensor a scene lacks) leaves no script behind.
    plans: list[tuple[str, SlurmPlan]] = []
    for cell in options.grid.cells():
        run_id = run_id_for(options, model, cell.spec)
        plans.append((run_id, _plan(options, model, scenes, run_id, cell.spec)))
    _check_job_scenes(options, (run_id for run_id, _ in plans))
    return tuple(write_plan_files(plan, options.out, run_id) for run_id, plan in plans)


def _prepare_slurm(options: SweepOptions) -> tuple[ModelSpec, dict[str, Scene]]:
    """The checks both Slurm forms share, and the scenes the scripts stage."""
    if options.slurm is None:
        raise SweepError("--slurm needs the site settings of SlurmSettings")
    model = _prepare(options)
    # Each cell's run id (<run-id>-<digest>) goes into #SBATCH --job-name, a header comment
    # and file names: Slurm mode takes the `model run` rule, not only the directory-name one.
    try:
        validate_run_id(options.run_id)
    except SlurmError as error:
        raise SweepError(f"--run-id: {error}") from None
    directories = _scene_directories(options.scenes, options.scene_ids)
    selected = _selected(directories, options.scene_ids)
    scenes = {scene_id: read_scene(directories[scene_id]) for scene_id in selected}
    _check_agent_axes(options, model, scenes.values(), "No script was written.")
    return model, scenes


def _plan(
    options: SweepOptions,
    model: ModelSpec,
    scenes: Mapping[str, Scene],
    run_id: str,
    spec: PerturbationSpec | None,
    array: ArrayJob | None = None,
) -> SlurmPlan:
    """The ``model run --slurm`` plan of one cell, or with ``array`` of all cells at once."""
    settings = options.slurm
    assert settings is not None
    return plan_sbatch(
        options.manifest,
        model,
        scenes_root=options.scenes,
        scenes=scenes,
        run_id=run_id,
        out_root=options.out,
        options=_run_options(options, model, spec, run_id),
        python=settings.python,
        logs_dir=settings.logs_dir,
        results_dir=settings.results_dir,
        partition=settings.partition,
        scratch_template=settings.scratch_template,
        gres=settings.gres,
        constraint=settings.constraint,
        array=array,
    )


@dataclass(frozen=True)
class ArrayEmission:
    """A sweep planned as one job array. Planning writes nothing: the limits are shown
    first, then ``write_slurm_array`` writes and ``submit_slurm_array`` submits.
    ``submitted`` is the record of the array already submitted for these same cells; its
    files are then kept and ``limits`` are that array's. ``made_from`` goes into the record."""

    plan: SlurmPlan
    cells: tuple[SweepCell, ...]
    limits: ArrayLimits
    made_from: Mapping[str, str]
    submitted: ArrayRecord | None = None


def check_array_limit(limit: int) -> int:
    """Refuse a number of cells running at once outside 1 to ``ARRAY_LIMIT_MAX``."""
    if not 1 <= limit <= ARRAY_LIMIT_MAX:
        raise SweepError(
            f"--slurm-array-limit must be 1 to {ARRAY_LIMIT_MAX} cells running at once, got "
            f"{limit}. Choose a number in that range; for more at once leave out "
            "--slurm-array and submit the per-cell scripts under your site's own policy."
        )
    return limit


def plan_slurm_array(options: SweepOptions) -> ArrayEmission:
    """Plan the sweep as one job array over its cells; nothing is written or submitted.

    Every cell is planned as its own job first, exactly as the per-cell form does, so each
    refusal of that form applies here and the array's ``--time`` is the longest of the
    cells' own limits. The array's script is then that same job with the cell's run id and
    its ``--perturb`` argument read from the task map by task index. An array of other
    cells that was already submitted under this run id is refused here.
    """
    if options.slurm is None or options.slurm.array_limit is None:
        raise SweepError("--slurm-array needs --slurm and a limit of cells running at once")
    limit = check_array_limit(options.slurm.array_limit)
    model, scenes = _prepare_slurm(options)
    cells = options.grid.cells()
    tasks: list[ArrayTask] = []
    plans: list[SlurmPlan] = []
    for cell in cells:
        run_id = run_id_for(options, model, cell.spec)
        plans.append(_plan(options, model, scenes, run_id, cell.spec))
        tasks.append(ArrayTask(run_id, _task_argv(cell)))
    staged = {(plan.scene_files, plan.raw_files, plan.checkpoints) for plan in plans}
    if len(staged) != 1:
        raise SweepError(
            "the cells do not stage the same files, so one script cannot serve them all; "
            "leave out --slurm-array to write one script per cell"
        )
    slowest = max(plans, key=lambda plan: clock_seconds(plan.time)).time
    specs = tuple((plan.job_spec, plan.job_spec_note) for plan in plans)
    array = ArrayJob(tuple(tasks), min(limit, len(tasks)), slowest, job_specs=specs)
    plan = _plan(options, model, scenes, options.run_id, None, array)
    submitted = submitted_record(options.out, options.run_id, plan)
    if submitted is None:  # a submitted array is shown as it is and writes no script
        _check_job_scenes(options, (task.run_id for task in tasks))
    limits = array_limits(plan, submitted)
    return ArrayEmission(plan, cells, limits, _made_from(options, model), submitted)


def _task_argv(cell: SweepCell) -> tuple[str, ...]:
    """The arguments of the cell's task. One word: a value that starts with "-" stays the
    option's value."""
    return (f"--perturb={cell.spec.canonical()}",)


def write_slurm_array(options: SweepOptions, emission: ArrayEmission) -> tuple[Path, ...]:
    """Write the array's script, its file lists, the task map, the cells' job specs and the
    record under ``<out>/.slurm/``, the record last; returns the script, the task map and the
    record. When this same array was already submitted (``emission.submitted``) nothing is written:
    its files stay as they were submitted.
    """
    record = record_for(emission.plan, options.run_id, made_from=emission.made_from)
    if emission.submitted is None:
        write_plan(emission.plan, options.out, options.run_id)
        write_array_record(options.out, options.run_id, record)
    return (
        options.out / record.script,
        options.out / record.task_map,
        record_path(options.out, options.run_id),
    )


def check_not_submitted(options: SweepOptions, emission: ArrayEmission) -> None:
    """Refuse a second submission of an array that is already submitted."""
    if emission.submitted is not None:
        raise SweepError(
            f"This sweep was already submitted as job array {emission.submitted.job_id}; a "
            "second submission would run every cell again. See it with robustness status, or "
            f"delete {record_path(options.out, options.run_id)} to submit again. Export the "
            "capsules of its runs first: they need that record."
        )


def submit_slurm_array(
    options: SweepOptions, emission: ArrayEmission, announce: Callable[[str], None]
) -> str:
    """``sbatch`` the written array once and record its job id; returns the job id.
    ``announce`` is given the id as soon as ``sbatch`` has answered, before the record is
    written (``coperceive.robustness.array.submit_array``)."""
    check_not_submitted(options, emission)
    return submit_array(options.out, options.run_id, emission.plan, announce, emission.made_from)


def run_id_for(options: SweepOptions, model: ModelSpec, spec: PerturbationSpec) -> str:
    """The cell's run id: stable for the same split, manifest, model, spec and options.

    Stability is what makes a re-run of the same sweep reuse the run directory, the
    cache under it and the evaluated files; a changed option, a changed scene split or a
    changed spec changes the id so two different predictions never share a run directory.
    """
    payload = {**_cell_inputs(options, model), "spec": spec.canonical()}
    return f"{options.run_id}-{_digest(payload, 5)}"


def _digest(value: object, size: int) -> str:
    """The blake2s digest, ``size`` bytes long, of ``value`` as canonical JSON."""
    text = json.dumps(value, sort_keys=True, separators=(",", ":"))
    return hashlib.blake2s(text.encode("utf-8"), digest_size=size).hexdigest()


def _cell_inputs(options: SweepOptions, model: ModelSpec) -> dict[str, object]:
    """What every cell's run id is made from, but for the cell's own fault spec."""
    inputs: dict[str, object] = {
        "manifest_sha256": manifest_sha256(options.manifest),
        "model": model.key,
        "scenes_root": str(options.scenes.resolve()),
        "agents": list(options.agent_ids) if options.agent_ids is not None else None,
        "source": options.source,
        "scenes": list(options.scene_ids) if options.scene_ids is not None else None,
        "raw_root": None if options.raw_root is None else str(options.raw_root.resolve()),
        "media_roots": [str(root.resolve()) for root in options.media_roots],
        "options": {key: options.options[key] for key in sorted(options.options)},
    }
    repair = repair_record(options, model)
    if repair is not None:
        # Only with --repair, so the run id of every sweep without it stays as it was. The
        # checked record: name, version and options in one spelling.
        inputs["repair"] = repair
    return inputs


#: The entry of ``made_from`` that is no part of a run id: the version that wrote the array.
VERSION_KEY = "coperceive"
#: The parts of a run id as a refusal names them; a model option is named by its own flag.
_INPUT_WORDS: Mapping[str, str] = {
    "model": "the model (--model)",
    "scenes_root": "the scenes folder (--scenes)",
    "agents": "the agents (--agents)",
    "source": "the source (--source)",
    "scenes": "the scene ids (--scene-ids)",
    "raw_root": "the raw folder (--raw-root)",
    "media_roots": "the media folders (--media-root)",
    "repair": "the repair (--repair, --repair-option)",
}


def _made_from(options: SweepOptions, model: ModelSpec) -> dict[str, str]:
    """``_cell_inputs`` for the array's record: the manifest's SHA-256 as it is, a digest of
    every other part (they hold folders), each model option on its own so a refusal can name
    it, and the version of coperceive."""
    inputs = _cell_inputs(options, model)
    out = {VERSION_KEY: coperceive_version(), "manifest_sha256": str(inputs.pop("manifest_sha256"))}
    del inputs["options"]
    for key, value in options.options.items():
        inputs[f"--option {key}"] = value
    return {**out, **{key: _digest(value, 8) for key, value in inputs.items()}}


def default_eval() -> EvalChoice:
    """The eval config used when ``--config`` is not passed."""
    return EvalChoice("default", DEFAULT_CONFIG, None)


def preset_eval(preset_id: str) -> EvalChoice:
    """The eval config of ``--preset``: the built-in evaluation preset, under its id.

    An unknown id is an error that lists the built-in ids."""
    preset = get_preset(preset_id)
    return EvalChoice(preset.id, preset.config, None, preset)


def sweep_preset(evals: Sequence[EvalChoice]) -> EvalPreset | None:
    """The evaluation preset the sweep's cells are scored under, or ``None``."""
    return next((choice.preset for choice in evals if choice.preset is not None), None)


def requirement_warning(preset_id: str, cells: Sequence[SweepCellResult]) -> str | None:
    """One ``warning:`` line when cells contradict what the sweep's preset declares.

    A perturbed cell contradicts a preset that declares ``noise: none`` by design: the
    line says how many cells that is, so nobody quotes them under the preset's name."""
    names = sorted({item.requirement for cell in cells for item in contradicted(cell.requirements)})
    if not names:
        return None
    count = sum(1 for cell in cells if contradicted(cell.requirements))
    return (
        f"warning: {count} of {len(cells)} cells contradict what evaluation preset "
        f"{preset_id!r} declares ({', '.join(name.replace('_', ' ') for name in names)}): "
        "their mAP was scored under the preset's rules, but not under what it assumes. Each "
        "cell's evaluation.json lists the result per requirement; quote a cell under the "
        "preset's name only when it contradicts none."
    )


def _prepare(options: SweepOptions) -> ModelSpec:
    """Validate everything that can be refused before a run: the limit, ids and scenes."""
    model = select_model(options.manifest, options.model)
    check_cell_limit(options.grid, options.max_cells)
    try:
        check_run_id(options.run_id)
    except PredictionError as error:
        raise SweepError(f"--run-id: {error}") from None
    _scene_directories(options.scenes, options.scene_ids)
    repair_record(options, model)  # a bad --repair is refused before the first cell
    return model


def repair_record(options: SweepOptions, model: ModelSpec) -> dict[str, object] | None:
    """``sweep.json``'s ``repair``: the method, its version and its checked options."""
    if options.repair is None:
        return None
    try:
        active = activate(options.repair, perturbed=True, modalities=model.inputs.modalities)
    except RepairError as error:
        raise SweepError(str(error)) from None
    return active.record()


def _scene_directories(root: Path, scene_ids: Sequence[str] | None) -> dict[str, Path]:
    try:
        found = scene_directories(root)
    except FileNotFoundError:
        raise SweepError(f"not a directory: {root}") from None
    if not found:
        raise SweepError(f"no scene directories under {root}")
    directories = {path.name: path for path in found}
    if scene_ids is not None:
        for scene_id in scene_ids:
            if scene_id not in directories:
                raise SweepError(f"no scene directory {scene_id!r} under {root}")
    return directories


def _selected(directories: Mapping[str, Path], scene_ids: Sequence[str] | None) -> list[str]:
    if scene_ids is None:
        return list(directories)
    return list(dict.fromkeys(scene_ids))


def _run_options(
    options: SweepOptions, model: ModelSpec, spec: PerturbationSpec | None, run_id: str
) -> RunOptions:
    work_dir = None if options.work_dir is None else options.work_dir / run_id
    return RunOptions(
        model=model.key,
        agent_ids=options.agent_ids,
        source=options.source,
        scene_ids=options.scene_ids,
        raw_root=options.raw_root,
        media_roots=options.media_roots,
        options=options.options,
        frame_timeout_s=options.frame_timeout_s,
        run_timeout_s=options.run_timeout_s,
        cache=options.cache,
        hash_inputs=options.hash_inputs,
        work_dir=work_dir,
        force=options.force,
        perturbation=spec,
        plugin_python=options.plugin_python,
        repair=options.repair,
        run_id_names_request=True,  # all of it is in the digest of ``run_id_for``
    )


def _evaluate_cell(
    options: SweepOptions, run_id: str, fingerprint: Fingerprint
) -> tuple[Mapping[str, EvalResult], tuple[RequirementResult, ...]]:
    out: dict[str, EvalResult] = {}
    requirements: tuple[RequirementResult, ...] = ()
    for choice in options.evals:
        if choice.preset is None:
            # No record is written on this path. One left by an earlier scoring of the
            # same cell (a sweep with --preset in this folder, or `eval run`) would name a
            # preset and a config the metrics below were not scored under: it goes when they
            # replace the earlier ones.
            report = evaluate_run(
                options.scenes,
                options.out,
                run_id,
                choice.config,
                scene_ids=options.scene_ids,
                created_utc=utc_now(),
                fingerprint=fingerprint,
                before_install=partial(replace_earlier, options.out, run_id),
            )
        else:
            # As `eval run --preset`: the preset beside the config in every metrics.json,
            # and an evaluation.json that holds it with the requirement results.
            scoring = score_run(
                options.scenes,
                options.out,
                run_id,
                config_path=None,
                protocol=None,
                scene_ids=options.scene_ids,
                created_utc=utc_now(),
                command="robustness sweep",
                preset=choice.preset.id,
                fingerprint=fingerprint,
            )
            report, requirements = scoring.report, scoring.requirements
        if report.errors:
            raise SweepError(f"eval {choice.name!r} of run {run_id}: " + "; ".join(report.errors))
        rows = collect(options.scenes, options.out, run_id)
        if not rows:
            raise SweepError(f"eval {choice.name!r} of run {run_id}: no evaluated scene")
        totals = aggregate(rows, choice.config.thresholds)
        maps: dict[str, float | None] = {}
        for threshold in choice.config.thresholds:
            raw = totals.get(ap_column(threshold))
            maps[ap_column(threshold)] = None if raw is None else float(cast(float, raw))
        out[choice.name] = EvalResult(
            criterion=choice.config.criterion,
            thresholds=choice.config.thresholds,
            display_threshold=choice.config.display_threshold,
            maps=maps,
        )
    return out, requirements


def _progress_line(result: SweepCellResult, total: int, options: SweepOptions) -> str:
    values = ", ".join(
        f"{axis.label}={_format_number(float(result.cell.values[axis.key]))}"
        for axis in options.grid.axes
    )
    maps = "; ".join(
        f"{choice.name} {result.evaluations[choice.name].display_field} "
        f"{_format_map(result.evaluations[choice.name].display_value)}"
        for choice in options.evals
    )
    work = (
        f"{len(result.report.completed)} run, {len(result.report.skipped)} skipped, "
        f"{result.report.cache_hits} cached"
    )
    if result.report.repair_missing:
        # Only for a repaired cell answered from a cache without this repair's diagnostics.
        work += f", {len(result.report.repair_missing)} without repair.json"
    return (
        f"cell {result.cell.index + 1}/{total}: run {result.run_id} "
        f"({values}, seed={result.cell.spec.seed}) {maps} [{work}]"
    )


# --- the document ---------------------------------------------------------------------


def _array_block(options: SweepOptions, run_ids: Sequence[str]) -> dict[str, object] | None:
    """The record of the job array that ran exactly these cells, for ``slurm_array``; None
    when no array was emitted for this run id under ``--out``, when it was emitted for other
    cells, or when its files cannot be read."""
    try:
        record = read_array_record(options.out, options.run_id)
        if record is None:
            return None
        tasks = read_tasks(options.out, record)
    except (SlurmError, OSError):
        return None
    if [task.run_id for task in tasks] != list(run_ids):
        return None
    return record.to_json()


def _document(
    options: SweepOptions,
    model: ModelSpec,
    cells: Sequence[SweepCellResult],
    aggregates: Sequence[SweepAggregate],
) -> dict[str, object]:
    assert options.manifest.source is not None
    document: dict[str, object] = {
        "format": SWEEP_FORMAT,
        "format_version": SWEEP_AGENTS_VERSION if options.grid.has_agent_axes else SWEEP_VERSION,
        "model": {
            "plugin": options.manifest.name,
            "model": model.key,
            "manifest": str(options.manifest.source),
            "manifest_sha256": manifest_sha256(options.manifest),
        },
        "dataset": {
            "scenes_root": str(options.scenes),
            "scene_ids": None if options.scene_ids is None else list(options.scene_ids),
        },
        "eval": [
            {"name": choice.name, "path": choice.path, "config": config_json(choice.config)}
            for choice in options.evals
        ],
    }
    preset = sweep_preset(options.evals)
    if preset is not None:
        # Once for the sweep, and only for --preset: without it the document is unchanged.
        document["preset"] = preset.reference
    repair = repair_record(options, model)
    if repair is not None:
        document["repair"] = repair  # only with --repair: without it the document is unchanged
    document["grid"] = {
        "axes": [axis.to_json() for axis in options.grid.axes],
        "seeds": list(options.grid.seeds),
        "combinations": options.grid.combination_count,
        "cells": options.grid.cell_count,
    }
    document["cells"] = [_cell_json(result) for result in cells]
    document["aggregates"] = [_aggregate_json(result, options) for result in aggregates]
    document["charts"] = _charts(options, aggregates)
    return document


def _cell_json(result: SweepCellResult) -> dict[str, object]:
    return {
        "index": result.cell.index,
        "run_id": result.run_id,
        "canonical": result.cell.spec.canonical(),
        "spec": result.cell.spec.to_json(),
        "eval": {name: _eval_json(value) for name, value in result.evaluations.items()},
    }


def _eval_json(evaluation: EvalResult) -> dict[str, object]:
    return {
        "criterion": evaluation.criterion,
        "thresholds": list(evaluation.thresholds),
        "mAP": {
            field: evaluation.maps[field]
            for field in (ap_column(threshold) for threshold in evaluation.thresholds)
        },
        "mAP_display": {
            "threshold": evaluation.display_threshold,
            "field": evaluation.display_field,
            "value": evaluation.display_value,
        },
    }


def _aggregates(
    options: SweepOptions, cells: Sequence[SweepCellResult]
) -> tuple[SweepAggregate, ...]:
    groups: dict[tuple[AxisValue, ...], list[SweepCellResult]] = {}
    order: list[tuple[AxisValue, ...]] = []
    for result in cells:
        key = tuple(result.cell.values[axis.key] for axis in options.grid.axes)
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(result)
    rows: list[SweepAggregate] = []
    for index, key in enumerate(order):
        values = {axis.key: value for axis, value in zip(options.grid.axes, key, strict=True)}
        rows.append(SweepAggregate(index, values, _aggregate_evaluations(options, groups[key])))
    return tuple(rows)


def _aggregate_evaluations(
    options: SweepOptions, group: Sequence[SweepCellResult]
) -> Mapping[str, Mapping[str, Stats]]:
    out: dict[str, Mapping[str, Stats]] = {}
    for choice in options.evals:
        out[choice.name] = {
            field: _stats([result.evaluations[choice.name].maps[field] for result in group])
            for field in (ap_column(threshold) for threshold in choice.config.thresholds)
        }
    return out


def _aggregate_json(result: SweepAggregate, options: SweepOptions) -> dict[str, object]:
    spec = _spec_for(options.grid.axes, result.values, 0).to_json()
    spec["seed"] = None
    evaluations: dict[str, object] = {}
    for choice in options.evals:
        fields = result.evaluations[choice.name]
        display_field = ap_column(choice.config.display_threshold)
        evaluations[choice.name] = {
            "criterion": choice.config.criterion,
            "thresholds": [float(threshold) for threshold in choice.config.thresholds],
            "mAP": {field: stats.to_json() for field, stats in fields.items()},
            "mAP_display": {
                "threshold": choice.config.display_threshold,
                "field": display_field,
                **fields[display_field].to_json(),
            },
        }
    return {"index": result.index, "spec": spec, "eval": evaluations}


def _charts(options: SweepOptions, aggregates: Sequence[SweepAggregate]) -> list[dict[str, object]]:
    charts: list[dict[str, object]] = []
    baseline = _baseline(options.grid, aggregates)
    for choice in options.evals:
        field = ap_column(choice.config.display_threshold)
        baseline_json: dict[str, object] | None = None
        if baseline is not None:
            baseline_json = {
                "threshold": choice.config.display_threshold,
                "field": field,
                **baseline.evaluations[choice.name][field].to_json(),
            }
        for axis in options.grid.axes:
            if axis.name == "max_agents":
                continue  # 0 is outside its range: no neutral slice is possible
            points: list[dict[str, object]] = []
            for value in axis.values:
                aggregate_row = _slice(options.grid, aggregates, axis, value)
                if aggregate_row is None:
                    continue
                points.append(
                    {
                        "value": value,
                        **aggregate_row.evaluations[choice.name][field].to_json(),
                    }
                )
            if not points:
                continue  # another swept axis has no neutral value in this grid
            chart: dict[str, object] = {"axis": axis.name, "unit": axis.unit}
            if axis.agent is not None:
                chart["agent"] = axis.agent
                chart["path"] = list(axis.path)
            chart.update(
                {
                    "eval": choice.name,
                    "metric": field,
                    "values": list(axis.values),
                    "baseline": baseline_json,
                    "points": points,
                }
            )
            charts.append(chart)
    return charts


def _baseline(grid: SweepGrid, aggregates: Sequence[SweepAggregate]) -> SweepAggregate | None:
    for aggregate_row in aggregates:
        if all(aggregate_row.values[axis.key] == 0 for axis in grid.axes):
            return aggregate_row
    return None


def _slice(
    grid: SweepGrid, aggregates: Sequence[SweepAggregate], axis: SweepAxis, value: AxisValue
) -> SweepAggregate | None:
    others = [candidate for candidate in grid.axes if candidate.key != axis.key]
    for aggregate_row in aggregates:
        if aggregate_row.values[axis.key] != value:
            continue
        if all(aggregate_row.values[other.key] == 0 for other in others):
            return aggregate_row
    return None


def _stats(values: Sequence[float | None]) -> Stats:
    numbers = [value for value in values if value is not None]
    if not numbers:
        return Stats(None, None, 0)
    mean = statistics.fmean(numbers)
    std = statistics.stdev(numbers) if len(numbers) > 1 else 0.0
    return Stats(mean, std, len(numbers))


def _count_label(count: int, singular: str) -> str:
    return f"{count} {singular}" if count == 1 else f"{count} {singular}s"


def _format_map(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.3f}"


def _format_number(value: float) -> str:
    return str(int(value)) if value == int(value) else format(value, "g")


def _write_json(path: Path, document: Mapping[str, object]) -> None:
    text = json.dumps(document, indent=2, allow_nan=False) + "\n"
    path.write_text(text, encoding="utf-8")


__all__ = [
    "AGENT_FIELDS",
    "AXES",
    "DEFAULT_ARRAY_LIMIT",
    "DEFAULT_MAX_CELLS",
    "SWEEP_AGENTS_VERSION",
    "SWEEP_FILE",
    "SWEEP_FORMAT",
    "SWEEP_VERSION",
    "ArrayEmission",
    "EvalChoice",
    "EvalResult",
    "SlurmSettings",
    "Stats",
    "SweepAggregate",
    "SweepAxis",
    "SweepCell",
    "SweepCellResult",
    "SweepError",
    "SweepGrid",
    "SweepOptions",
    "SweepResult",
    "check_array_limit",
    "check_cell_limit",
    "check_not_submitted",
    "check_scorable",
    "default_eval",
    "emit_slurm",
    "emit_slurm_files",
    "load_grid",
    "parse_grid",
    "plan_slurm_array",
    "preset_eval",
    "requirement_warning",
    "run_id_for",
    "run_sweep",
    "submit_slurm_array",
    "sweep_preset",
    "write_slurm_array",
]
