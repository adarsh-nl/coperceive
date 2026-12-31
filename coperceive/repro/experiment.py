# SPDX-License-Identifier: Apache-2.0
"""The experiment, run and job blocks of a capsule (repro card version 2) as dataclasses.

Each field is a key of the block's JSON, under the same name. The version 2 schema is
the one place where the rules of a value live: ``from_json`` asks the schema before it
builds an object, ``to_json`` asks it before it hands the JSON out, and the classes
check nothing by themselves. An unknown fact is ``None``, as in the file. A value is
never converted on the way: a number keeps its type, and a value that is not JSON (a
number that is not finite, a key that is not text) is a problem the schema check reports.

JSON arrays are tuples here. Two fields stay plain JSON values: an override's or a
noise row's ``value`` (a scalar or a list) and the experiment's ``fault`` object.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, fields, is_dataclass
from types import NoneType, UnionType
from typing import Any, Union, cast, get_args, get_origin, get_type_hints

from coperceive.repro.capsule import experiment_id
from coperceive.repro.schema import ReproError, validate_experiment, validate_job, validate_run

JOB_KIND = "model-run"
# Stands in for the id while the schema is asked, so the id is computed only from a block
# the schema accepts (canonical JSON exists for JSON values only).
_NO_ID = "exp-" + "0" * 12
# A field with this metadata key is left out of the JSON while it is ``None``: an optional key
# added after capsules were written, so that their JSON and their ids stay as they were.
OMIT_NONE = "coperceive.omit_none"


@dataclass(frozen=True)
class DatasetRef:
    id: str | None
    version: str | None
    manifest_sha256: str | None
    adapter: str | None


@dataclass(frozen=True)
class SplitRef:
    name: str | None
    scene_count: int | None
    scene_ids: tuple[str, ...] | None
    scene_ids_sha256: str | None
    listing_sha256: str | None


@dataclass(frozen=True)
class Repository:
    """Where a model's code came from, without a URL. ``package`` is the top-level Python
    package a registered codebase is imported as (``coperceive model clone``); it is absent
    from the JSON when it was not recorded."""

    forge: str
    owner: str
    name: str
    commit: str
    package: str | None = field(default=None, metadata={OMIT_NONE: True})


@dataclass(frozen=True)
class ModelRef:
    plugin: str
    plugin_version: str | None
    key: str
    manifest_sha256: str | None
    code: Repository | None


@dataclass(frozen=True)
class CheckpointRef:
    file_name: str | None
    sha256: str | None
    md5: str | None
    size_bytes: int | None


@dataclass(frozen=True)
class Override:
    """One config override: the keys from the top of the config, and the value set there."""

    path: tuple[str, ...]
    value: object


@dataclass(frozen=True)
class ConfigRef:
    base_sha256: str | None
    overrides: tuple[Override, ...]


@dataclass(frozen=True)
class PresetRef:
    id: str
    sha256: str


@dataclass(frozen=True)
class EvalRef:
    preset: PresetRef | None
    protocol: str | None
    config_sha256: str | None


@dataclass(frozen=True)
class Seeds:
    fault: int | None
    model: str | None


@dataclass(frozen=True)
class TrainBlock:
    """What a training adds to an experiment: the epoch limit, the seed, and whether it
    continues from the checkpoint the experiment's checkpoint block names."""

    epochs: int | None
    seed: int | None
    resume: bool


@dataclass(frozen=True)
class Experiment:
    """What was asked for, before any run. Its id comes from its content. ``train`` is set
    only for a training and is absent from the JSON otherwise, so an experiment written
    before it existed keeps its JSON and its id."""

    dataset: DatasetRef
    split: SplitRef
    model: ModelRef
    checkpoint: CheckpointRef
    config: ConfigRef
    eval: EvalRef
    fault: Mapping[str, object] | None
    seeds: Seeds
    train: TrainBlock | None = field(default=None, metadata={OMIT_NONE: True})

    @property
    def id(self) -> str:
        """``exp-`` plus 12 hex digits of the sha256 of this block's canonical JSON. A
        ``ReproError`` when a value of the block is not JSON; ``problems`` says which."""
        return experiment_id(_encode(self))

    def problems(self) -> list[str]:
        """What the schema refuses in this experiment. Empty means it can be written. It
        never raises: the schema is asked before the id is computed."""
        return validate_experiment(self._unstamped())

    def to_json(self) -> dict[str, object]:
        """The ``experiment`` block, with its id. A value the schema refuses is an error."""
        body = _checked(self._unstamped(), validate_experiment, "experiment")
        return {**body, "id": experiment_id(body)}

    def _unstamped(self) -> dict[str, object]:
        return {"id": _NO_ID, **cast(dict[str, object], _encode(self))}

    @staticmethod
    def from_json(document: object) -> Experiment:
        """The experiment of a JSON block the schema accepts and whose id matches its content."""
        body = _checked(document, validate_experiment, "experiment")
        experiment = cast(Experiment, _decode(Experiment, body))
        if body.get("id") != experiment.id:
            raise ReproError(
                f"The experiment's id is {body.get('id')}, but its content gives "
                f"{experiment.id}. The block was changed after it was written; build the "
                "experiment again instead of editing it."
            )
        return experiment


@dataclass(frozen=True)
class Scheduler:
    kind: str
    job_id: str | None
    array_task_id: int | None


@dataclass(frozen=True)
class Hardware:
    gpu: str | None


@dataclass(frozen=True)
class RunCode:
    """``coperceive_changed``: whether the coperceive tree had changes that are not in its
    commit; absent from the JSON when that is not known."""

    coperceive_commit: str | None
    plugin_commit: str | None
    coperceive_changed: bool | None = field(default=None, metadata={OMIT_NONE: True})


@dataclass(frozen=True)
class Counts:
    scenes: int | None
    frames_run: int | None
    cache_hits: int | None
    boxes_written: int | None


@dataclass(frozen=True)
class Timings:
    """Seconds. Only the five timings coperceive names."""

    staging_s: float | None
    conversion_s: float | None
    inference_s: float | None
    per_sample_s: float | None
    wall_s: float | None


@dataclass(frozen=True)
class BoxDigest:
    scene_id: str
    sha256: str
    rows: int


@dataclass(frozen=True)
class Outputs:
    boxes: tuple[BoxDigest, ...] | None


@dataclass(frozen=True)
class Row:
    """A name chosen by a user or a plugin, as a row and never as a JSON key."""

    name: str
    value: object


@dataclass(frozen=True)
class TrainedCheckpoint:
    """One checkpoint of a training run and the validation value of its epoch, if any."""

    epoch: int
    file_name: str
    size_bytes: int
    validation: float | None


@dataclass(frozen=True)
class RunFile:
    file_name: str
    sha256: str


@dataclass(frozen=True)
class CurveDigest:
    sha256: str
    train_points: int
    validation_points: int


@dataclass(frozen=True)
class TrainingRecord:
    """What a training run left in its run folder: the ``training`` key of a run block."""

    metric: str
    better: str
    checkpoints: tuple[TrainedCheckpoint, ...]
    best: str | None
    files: tuple[RunFile, ...]
    curve: CurveDigest | None


@dataclass(frozen=True)
class RunRecord:
    """What happened: the ``run`` block. ``training`` is set only in the record of a
    training run and is absent from the JSON otherwise."""

    run_id: str
    status: str
    started_utc: str | None
    ended_utc: str | None
    scheduler: Scheduler
    hardware: Hardware
    code: RunCode
    counts: Counts
    timings: Timings
    outputs: Outputs
    eval_noise: str | None
    trained_with_noise: tuple[Row, ...] | None
    # What the plugin says it loaded from the checkpoint; the model key alone does not say.
    loaded_model: str | None
    training: TrainingRecord | None = field(default=None, metadata={OMIT_NONE: True})

    def problems(self) -> list[str]:
        return validate_run(_encode(self))

    def to_json(self) -> dict[str, object]:
        """The ``run`` block. A value the schema refuses is an error."""
        return _checked(_encode(self), validate_run, "run")

    @staticmethod
    def from_json(document: object) -> RunRecord:
        return cast(RunRecord, _decode(RunRecord, _checked(document, validate_run, "run")))


@dataclass(frozen=True)
class Renderer:
    name: str
    coperceive_commit: str | None


@dataclass(frozen=True)
class BindingRef:
    """An option value that names a file or a folder: the name of its binding."""

    binding: str


@dataclass(frozen=True)
class JobOption:
    name: str
    value: str | BindingRef


@dataclass(frozen=True)
class Capture:
    """``--capture-features``: ``max_bytes`` is ``--capture-max-bytes``, ``None`` when the
    job uses the default budget."""

    max_bytes: int | None


@dataclass(frozen=True)
class Flags:
    """The job's flags. ``eval_preset`` is the evaluation preset of ``--eval-preset`` and
    ``capture`` the feature capture of ``--capture-features``; each is absent from the JSON
    when not given, so a job spec written before it existed keeps its JSON and every id
    that hashes it."""

    evaluate: bool
    eval_protocol: str | None
    cache: bool
    hash_inputs: bool
    auto_dependencies: bool
    force: bool
    frame_timeout_s: float | None
    run_timeout_s: float | None
    eval_preset: str | None = field(default=None, metadata={OMIT_NONE: True})
    capture: Capture | None = field(default=None, metadata={OMIT_NONE: True})


@dataclass(frozen=True)
class EstimateModel:
    """What one model of the job adds to the estimate, and where the seconds came from:
    ``manifest`` (the plugin's stated resources) or ``earlier-run`` (a measured run)."""

    model: str
    source: str
    staging_s: float
    conversion_s: float
    per_sample_s: float


@dataclass(frozen=True)
class Estimate:
    """What the job script's opening comment says the time limit was computed from: the
    number of samples, and one entry for each model the job runs, in the order it runs them."""

    samples: int
    models: tuple[EstimateModel, ...]


@dataclass(frozen=True)
class Slurm:
    """The resolved values of the job header. ``time`` is pinned, never estimated again;
    ``estimate`` is what that limit was computed from when the job was planned.
    ``own_gres`` and ``own_constraint`` say whether the run passed that value itself (the
    script then carries a comment line saying so) or took the manifest's."""

    job_name: str
    partition: str
    gres: str | None
    own_gres: bool
    constraint: str | None
    own_constraint: bool
    cpus: int
    mem_gb: int
    time: str
    modules: tuple[str, ...]
    interpreter_module: str | None
    scratch_template: tuple[str, ...]
    estimate: Estimate


@dataclass(frozen=True)
class Binding:
    """One path the job needs, by name. The path itself is never stored."""

    name: str
    kind: str
    role: str | None = None
    relative: str | None = None
    file_name: str | None = None
    sha256: str | None = None


@dataclass(frozen=True)
class ArrayTaskRef:
    """The task of a job array that a run was: the sweep's or grid's run id, the task's index
    among the array's tasks, the array's job number and the hash of its script, the one
    that ran."""

    kind: str
    run_id: str
    task_index: int
    tasks: int
    job_id: str | None
    script_sha256: str


@dataclass(frozen=True)
class JobRepair:
    """``--repair``: the method with its version and all its options as the run records them
    (``provenance.repair``, one row per option in name order), and the options ``given`` with
    ``--repair-option``, in the command's order, so a rerun writes the same words."""

    name: str
    version: str
    options: tuple[Row, ...]
    given: tuple[Row, ...]

    @staticmethod
    def of(record: Mapping[str, object], given: Sequence[tuple[str, str]]) -> JobRepair:
        """From ``ActiveRepair.record()`` and the options as given."""
        options = cast(Mapping[str, object], record["options"])
        return JobRepair(
            name=str(record["name"]),
            version=str(record["version"]),
            options=tuple(Row(name, options[name]) for name in sorted(options)),
            given=tuple(Row(name, value) for name, value in given),
        )

    def record(self) -> dict[str, object]:
        """The repair as ``run.json`` records it."""
        options = {row.name: row.value for row in self.options}
        return {"name": self.name, "version": self.version, "options": options}


@dataclass(frozen=True)
class JobSpec:
    """The planned cluster job: the ``job`` block, also written beside the job script.
    ``array`` is set only for a run that was one task of a job array and is absent from the
    JSON otherwise; the other fields then plan that one run as a single job. ``repair`` is
    set only for a job with a repair method, and absent in the same way."""

    renderer: Renderer
    run_id: str
    model: str | None
    scene_ids: tuple[str, ...] | None
    agents: tuple[str, ...] | None
    source: str | None
    options: tuple[JobOption, ...]
    flags: Flags
    perturbation: str | None
    slurm: Slurm
    bindings: tuple[Binding, ...]
    script_sha256: str | None
    kind: str = JOB_KIND
    array: ArrayTaskRef | None = field(default=None, metadata={OMIT_NONE: True})
    repair: JobRepair | None = field(default=None, metadata={OMIT_NONE: True})

    def problems(self) -> list[str]:
        """What the schema refuses in this job. Empty means a job spec can be written."""
        return validate_job(_encode(self))

    def to_json(self) -> dict[str, object]:
        """The ``job`` block. A value the schema refuses is an error."""
        return _checked(_encode(self), validate_job, "job spec")

    @staticmethod
    def from_json(document: object) -> JobSpec:
        return cast(JobSpec, _decode(JobSpec, _checked(document, validate_job, "job spec")))


def scratch_segments(template: str) -> tuple[str, ...] | None:
    """A scratch template as the segments the format stores, leading ``/`` implied.

    ``None`` when the template does not start with ``/``: its segments would then stand
    for another folder. Whether each segment fits is the schema's question.
    """
    if not template.startswith("/"):
        return None
    return tuple(template[1:].split("/"))


def scratch_text(segments: tuple[str, ...]) -> str:
    """The scratch template that ``segments`` stand for."""
    return "/" + "/".join(segments)


def _checked(
    document: object, validate: Callable[[object], list[str]], what: str
) -> dict[str, object]:
    problems = validate(document)
    if problems:
        more = f" (and {len(problems) - 1} more)" if len(problems) > 1 else ""
        raise ReproError(
            f"The {what} does not fit repro card version 2: {problems[0]}{more}. Change that "
            "value, or leave the fact out as null where the format allows it."
        )
    return cast(dict[str, object], document)


def _encode(value: Any) -> Any:
    """A dataclass tree as plain JSON: objects for dataclasses and mappings, lists for tuples."""
    if is_dataclass(value) and not isinstance(value, type):
        return {
            item.name: _encode(getattr(value, item.name))
            for item in fields(value)
            if not (item.metadata.get(OMIT_NONE) and getattr(value, item.name) is None)
        }
    if isinstance(value, (tuple, list)):
        return [_encode(item) for item in cast(Sequence[Any], value)]
    if isinstance(value, Mapping):
        return {key: _encode(item) for key, item in cast(Mapping[Any, Any], value).items()}
    return value


def _decode(hint: Any, value: Any) -> Any:
    """``value`` as the type a field's annotation names. The schema has accepted it, so the
    shapes are known; a value is never converted, which keeps ``64`` and ``64.0`` apart."""
    if value is None:
        return None
    if is_dataclass(hint):
        build = cast(Callable[..., object], hint)
        hints = get_type_hints(build)
        return build(**{f.name: _decode(hints[f.name], value.get(f.name)) for f in fields(hint)})
    origin = get_origin(hint)
    if origin is tuple:
        return tuple(_decode(get_args(hint)[0], item) for item in value)
    if origin in (Union, UnionType):
        options = [option for option in get_args(hint) if option is not NoneType]
        fitting = [o for o in options if is_dataclass(o) == isinstance(value, dict)]
        return _decode((fitting or options)[0], value)
    return value
