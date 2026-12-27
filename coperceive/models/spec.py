# SPDX-License-Identifier: Apache-2.0
"""The model plugin manifest (spec §Manifest): YAML to frozen dataclasses with key-path errors.

Read without importing the plugin: its environment is not coperceive's, and the manifest
bytes are hashed for provenance and the cache key.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import yaml

from coperceive.adapters.paths import PathError, Template
from coperceive.errors import CoperceiveError

SPEC_VERSION = 1
GROUP = "coperceive.models"
PLACEHOLDERS = frozenset({"python", "plugin_dir", "work_dir", "model"})
RAW_PLACEHOLDERS = frozenset({"scene", "agent", "agent_root", "sensor", "time_us", "frame"})
MODALITIES = ("camera", "lidar", "radar")
AGENT_TYPES = ("vehicle", "uav", "infrastructure", "other")
# `inputs.frame_inputs`: what a model can read from a `frame` message (spec §Inputs).
FRAME_INPUT_KINDS = ("poses", "points", "images")
OPTION_TYPES = ("str", "int", "float", "bool")
# `zoo.fusion`: where a cooperative model combines its agents (spec §Zoo entry).
FUSION_KINDS = ("early", "late", "intermediate")
ERROR_CODES = ("unsupported", "configure_failed", "frame_failed", "cancelled", "bad_message")
# `train.needs`: what a training entry can ask the command line for (spec §Training).
TRAIN_NEEDS = ("config", "train_root", "validate_root")

# Always used with fullmatch: `re.match('^...$')` also accepts a final "\n", and these names
# reach `#SBATCH --job-name` and comment lines of the --slurm job script.
_NAME = re.compile(r"[a-z0-9_-]+")
# `environment.secrets` are environment variable names (POSIX portable form).
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# `resources.slurm_constraint` is a Slurm --constraint feature expression: feature names,
# `&` AND, `|` OR, `*` counts, `[...]` matching OR and `(...)` grouping. It is written into
# `#SBATCH --constraint="..."`, so a quote, backslash, space or line break is refused.
_SLURM_CONSTRAINT = re.compile(r"[A-Za-z0-9_.,:&|*()\[\]-]+")
# `outputs.artifacts` (and so `transient_artifacts` and `depends_on[].artifact`) name a
# directory `artifacts/<model>/<name>` and reach the --slurm job script raw inside an rsync
# `--exclude='...'` pattern: a plain path segment, no quote, glob, slash or `.`/`..`.
_ARTIFACT_NAME = re.compile(r"[A-Za-z0-9_.-]+")
# `environment.modules` entries become `module load <name>` lines of the job script: an Lmod
# or Environment Modules name such as `nvidia/cuda-11.x_cudnn-8.6`, `foss@2023a`.
_MODULE_NAME = re.compile(r"[A-Za-z0-9_.+/@:-]+")
# `train.overrides` entries are top-level keys of a training config.
_CONFIG_SECTION = re.compile(r"[A-Za-z0-9_]+")
# `train.writes.curve.validation_metric` is a key of the curve file's `values`.
_METRIC_NAME = re.compile(r"[a-z0-9_]+")
_ARGV_FIELD = re.compile(r"\{([^{}]*)\}")
# ``{option:NAME}`` in ``commands.batch``/``commands.live``: the validated effective value of
# the model's option NAME, which lets a child that needs a file to hash at ``hello`` receive
# it in argv before the parent may send ``configure`` (the OpenCOOD plugin's checkpoint).
_OPTION_FIELD_PREFIX = "option:"
# A model that takes config overrides declares this option, and the manifest the command of
# the same name that checks them (spec §Config overrides; coperceive.models.overrides).
CONFIG_OVERRIDES = "config_overrides"


class ModelSpecError(CoperceiveError):
    """The manifest is malformed, or an option or model name is wrong."""


# --- dataclasses (spec §Manifest) ---------------------------------------------------------


@dataclass(frozen=True)
class Licence:
    spdx: str | None
    notice: str
    citation: str | None


@dataclass(frozen=True)
class Environment:
    kind: str  # conda | python | current | container
    value: str | None  # env name or prefix, interpreter path, or container image
    modules: tuple[str, ...]
    secrets: tuple[str, ...]
    inherit_ld_library_path: bool
    container_runtime: str | None = None


@dataclass(frozen=True)
class EgoRule:
    """How a model picks the agent it treats as the ego (spec §Inputs, ``ego``).

    ``option`` names a ``str`` option whose non-empty value is the ego's agent id;
    otherwise the ego is the first agent of type ``first_of_type`` among the run's agents.
    """

    option: str | None
    first_of_type: str | None


@dataclass(frozen=True)
class Inputs:
    modalities: tuple[str, ...]
    agents: tuple[str, ...] | None  # None means any
    sensors: tuple[str, ...]
    frames: str  # single | sequence
    raw: tuple[Template, ...]
    raw_agent_roots: Mapping[str, str]
    raw_clock: tuple[int, int] | None  # (scale_us, offset_us)
    other_runs: bool
    # What the model reads from a `frame` message, out of FRAME_INPUT_KINDS. Empty: it
    # reads raw files itself, so a perturbation of the frame cannot reach it. None: the
    # manifest does not say.
    frame_inputs: tuple[str, ...] | None = None
    ego: EgoRule | None = None


@dataclass(frozen=True)
class Outputs:
    categories: tuple[str, ...]
    score_note: str
    sources: tuple[tuple[str, str], ...]
    agent: str
    artifacts: tuple[str, ...]
    deterministic: bool
    # Artefacts that only a dependent model of the same job consumes (an 11 GB set of track
    # queries): never cached and never copied home (Adarsh, 2026-10-19).
    transient_artifacts: tuple[str, ...] = ()


@dataclass(frozen=True)
class Resources:
    gpu: bool
    memory_gb: int
    seconds_per_sample: float
    staging_seconds: float
    conversion_seconds: float
    frame_timeout_s: float
    run_timeout_s: float | None
    grace_s: float
    slurm_constraint: str | None
    max_inflight: int
    cpus: int = 1  # Slurm --cpus-per-task (Adarsh, 2026-10-18: default 1, --mem default 2G)


@dataclass(frozen=True)
class Dependency:
    model: str
    artifact: str


@dataclass(frozen=True)
class OptionSpec:
    type: str
    # None when the manifest declares no default: such an option is required (the
    # validated effective value then has to come from the caller's --option).
    default: object | None
    choices: tuple[object, ...] | None
    description: str | None
    required: bool = False


@dataclass(frozen=True)
class CheckpointSpec:
    """A model whose checkpoint is a file named by one of its options.

    The option's value reaches the child in ``commands.batch`` through a
    ``{option:<name>}`` placeholder (so a worker can hash it for ``hello`` before
    ``configure``), and ``--slurm`` stages that file into the job's scratch and rewrites
    the inner ``--option`` to the staged copy.
    """

    option: str


@dataclass(frozen=True)
class CodeSpec:
    """A model whose code can come from a clone of ``coperceive model clone``.

    ``option`` names the clone folder. A run that sets it and gives no ``--plugin-python``
    takes the interpreter the clone command recorded beside that folder.
    """

    option: str


@dataclass(frozen=True)
class ZooEntry:
    """What a chooser lists for a model without running it (spec §Zoo entry).

    Statements of the manifest's author, not measurements: the checkpoint a run loads is
    still the authority, and ``run.json`` records what that checkpoint's own config says.
    """

    title: str
    dataset: str  # the dataset the checkpoint was trained on, by adapter name where one exists
    fusion: str  # one of FUSION_KINDS
    method: str  # the fusion method or model name, as the model's codebase spells it
    # The same two values a child reports on `configured` (spec §Protocol): the noise the
    # plugin applies when it evaluates, and what the checkpoint says it was trained with
    # (None: its config states nothing).
    eval_noise: str
    trained_with_noise: Mapping[str, object] | None


@dataclass(frozen=True)
class ModelSpec:
    key: str
    description: str | None
    checkpoint_md5: str | None
    inputs: Inputs
    outputs: Outputs
    resources: Resources
    depends_on: tuple[Dependency, ...]
    options: Mapping[str, OptionSpec]
    checkpoint: CheckpointSpec | None = None
    zoo: ZooEntry | None = None
    code: CodeSpec | None = None


@dataclass(frozen=True)
class Commands:
    batch: tuple[str, ...]
    live: tuple[str, ...]
    # Checks config overrides against the checkpoint's own config (spec §Config overrides).
    config_overrides: tuple[str, ...] | None = None


@dataclass(frozen=True)
class TrainCurve:
    """How a training entry's log lines become curve points (spec §Training): regular
    expressions with named groups; every match in a line of the log is read once."""

    train_line: str  # groups: epoch, iteration and, optionally, of
    term: str  # groups: name, value; searched after a train match, up to the next match
    validation_line: str | None  # groups: epoch, value
    validation_metric: str
    better: str  # lower | higher
    epoch_base: int  # 0 or 1: what the log counts its first epoch as


@dataclass(frozen=True)
class TrainPackage:
    """``train.writes.package``: how one checkpoint of a run becomes the archive a model run
    loads (spec §Training): the run folder's files the archive holds beside it, and whether
    a whole checkpoint is itself a zip archive (so a cut-off one can be told apart)."""

    files: tuple[str, ...]
    checkpoint_format: str | None  # "zip", or None when nothing is known about the file


@dataclass(frozen=True)
class TrainSpec:
    """The optional ``train`` block: a plugin that can train says how its entry is started,
    what it needs and what it writes into the run folder (spec §Training)."""

    command: tuple[str, ...]
    needs: tuple[str, ...]  # a subset of TRAIN_NEEDS
    overrides: tuple[str, ...]  # config sections a run may override
    gpu: bool
    cpus: int
    memory_gb: int
    checkpoints: str  # a checkpoint's file name with {epoch} once
    curve: TrainCurve
    package: TrainPackage | None = None


@dataclass(frozen=True)
class Manifest:
    spec_version: int
    name: str
    version: str
    licence: Licence
    environment: Environment
    models: Mapping[str, ModelSpec]
    commands: Commands
    notes: str | None
    source: Path | None
    train: TrainSpec | None = None


# --- loading ------------------------------------------------------------------------------


def load_manifest(path: Path) -> Manifest:
    """The manifest in ``path``. Its ``source`` is always a full path: the plugin's folder is
    taken from it, and the child starts in another folder than its parent. A link is not
    resolved, so the plugin's folder is the one that holds the link."""
    try:
        payload = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ModelSpecError(f"cannot read {path}: {exc}") from exc
    except yaml.YAMLError as exc:
        raise ModelSpecError(f"{path}: not valid YAML: {exc}") from exc
    return parse_manifest(payload, source=path.absolute())


def parse_manifest(payload: object, *, source: Path | None) -> Manifest:
    root = _Node("", payload)
    version = root.int("spec_version")
    if version != SPEC_VERSION:
        raise ModelSpecError(f"spec_version: expected {SPEC_VERSION}, got {version}")
    name = root.str("name")
    if not _NAME.fullmatch(name):
        raise ModelSpecError(f"name: expected [a-z0-9_-]+, got {name!r}")
    plugin_version = root.str("version")
    licence = _licence(root.sub("licence"))
    environment = _environment(root.sub("environment"))
    models = _models(root.sub("models"))
    commands, option_refs = _commands(root.sub("commands"))
    train = _train(root.sub("train", optional=True))
    if train is not None:
        option_refs += _option_refs("train.command", train.command)
    _check_option_refs(models, option_refs)
    _check_config_overrides(models, commands)
    notes = root.opt_str("notes")
    root.done()
    return Manifest(
        spec_version=version,
        name=name,
        version=plugin_version,
        licence=licence,
        environment=environment,
        models=models,
        commands=commands,
        notes=notes,
        source=source,
        train=train,
    )


def manifest_sha256(manifest: Manifest) -> str:
    """SHA-256 of the manifest file bytes (provenance and the cache key)."""
    if manifest.source is None:
        raise ModelSpecError("manifest has no source file to hash")
    return hashlib.sha256(manifest.source.read_bytes()).hexdigest()


def render_argv(
    manifest: Manifest,
    command: str,
    *,
    python: Path,
    plugin_dir: Path,
    work_dir: Path,
    model: str,
    options: Mapping[str, object] | None = None,
) -> list[str]:
    """``commands.<command>`` (or, for ``train``, ``train.command``) with the closed
    placeholder set substituted; no shell.

    ``{option:NAME}`` resolves to the model's validated effective option value
    (``options``); booleans render ``true``/``false``, numbers without a trailing ``.0``.
    """
    label = f"commands.{command}"
    if command == "train":
        if manifest.train is None:
            raise ModelSpecError(f"{manifest.name}: the manifest has no train block")
        template, label = manifest.train.command, "train.command"
    elif command == CONFIG_OVERRIDES:
        if manifest.commands.config_overrides is None:
            raise ModelSpecError(f"{manifest.name}: the manifest has no {label}")
        template = manifest.commands.config_overrides
    else:
        template = manifest.commands.batch if command == "batch" else manifest.commands.live
    values = {
        "python": str(python),
        "plugin_dir": str(plugin_dir),
        "work_dir": str(work_dir),
        "model": model,
    }

    def replace(match: re.Match[str]) -> str:
        field = match.group(1)
        if field in values:
            return values[field]
        if field.startswith(_OPTION_FIELD_PREFIX):
            name = field[len(_OPTION_FIELD_PREFIX) :]
            if options is None or name not in options:
                raise ModelSpecError(f"{label}: no value for {{option:{name}}}")
            return option_text(options[name])
        raise ModelSpecError(f"{label}: unknown placeholder {{{field}}}")

    return [_ARGV_FIELD.sub(replace, arg) for arg in template]


def option_text(value: object) -> str:
    """One option value as it appears in argv or on the command line."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return format(value, "g")
    return str(value)


def select_model(manifest: Manifest, name: str | None) -> ModelSpec:
    """The one model, or the named one; an error listing the names when ambiguous."""
    names = ", ".join(manifest.models)
    if name is None:
        if len(manifest.models) == 1:
            return next(iter(manifest.models.values()))
        if "default" in manifest.models:  # the convention of ADR 0011 decision 1
            return manifest.models["default"]
        raise ModelSpecError(f"--model is required; {manifest.name} has models: {names}")
    spec = manifest.models.get(name)
    if spec is None:
        raise ModelSpecError(f"{manifest.name} has no model {name!r}; models: {names}")
    return spec


def checkpoint_pattern(template: str) -> re.Pattern[str]:
    """A ``train.writes.checkpoints`` file name template as a pattern over file names; its
    one group is the epoch number."""
    before, _, after = template.partition("{epoch}")
    return re.compile(re.escape(before) + r"([0-9]{1,9})" + re.escape(after))


def check_slurm_constraint(value: str, path: str = "slurm_constraint") -> str:
    """``value`` when it is a Slurm ``--constraint`` feature expression the job script can
    carry inside ``#SBATCH --constraint="..."``; a ModelSpecError naming ``path`` else."""
    if _SLURM_CONSTRAINT.fullmatch(value) is None:
        raise ModelSpecError(
            f"{path}: {value!r} is not a Slurm feature expression; use feature names "
            "(letters, digits, '_', '.', '-', ':', ',') joined by '&', '|', '*' counts, "
            "'[...]' and '(...)', with no spaces, quotes or line breaks"
        )
    return value


def check_artifact_name(value: str, path: str = "outputs.artifacts") -> str:
    """An artefact name is one plain path segment: ``[A-Za-z0-9_.-]+``, not ``.``/``..``."""
    if value in {".", ".."} or _ARTIFACT_NAME.fullmatch(value) is None:
        raise ModelSpecError(
            f"{path}: {value!r}: artifact names are [A-Za-z0-9_.-]+ (not '.' or '..'); "
            "they name a directory and reach the --slurm job script"
        )
    return value


def check_module_name(value: str, path: str = "environment.modules") -> str:
    """A ``module load`` name: ``[A-Za-z0-9_.+/@:-]+`` and no ``.``/``..`` segment."""
    if _MODULE_NAME.fullmatch(value) is None or any(
        segment in {".", ".."} for segment in value.split("/")
    ):
        raise ModelSpecError(
            f"{path}: {value!r}: module names are [A-Za-z0-9_.+/@:-]+ without a '.' or "
            "'..' segment; each becomes a `module load` line of the --slurm job script"
        )
    return value


def check_model_key(value: str, path: str = "models") -> str:
    """A model key or option name: ``[a-z0-9_-]+``."""
    if _NAME.fullmatch(value) is None:
        raise ModelSpecError(f"{path}: {value!r}: model keys and option names are [a-z0-9_-]+")
    return value


def check_secret_name(value: str, path: str = "environment.secrets") -> str:
    """``value`` when it is an environment variable name; a ModelSpecError naming ``path``
    else. Secret names are written into a comment line of the --slurm job script."""
    if _ENV_NAME.fullmatch(value) is None:
        raise ModelSpecError(
            f"{path}: {value!r} is not an environment variable name ([A-Za-z_][A-Za-z0-9_]*)"
        )
    return value


def check_options(spec: ModelSpec, given: Mapping[str, str]) -> dict[str, object]:
    """Typed option values with defaults filled; an unknown name or a bad value is an error.

    An option declared without a default is required: a missing one is refused here, before
    a run or a Slurm script starts, with a message that names the option and how to pass it.
    """
    out: dict[str, object] = {}
    missing: list[str] = []
    for key, option in spec.options.items():
        if option.required:
            missing.append(key)
        else:
            out[key] = option.default
    for key, text in given.items():
        option = spec.options.get(key)
        if option is None:
            known = ", ".join(spec.options) or "none"
            raise ModelSpecError(f"unknown option {key!r} for model {spec.key}; known: {known}")
        if option.required and not text:
            # An empty value is not a value: leave it in missing for the error below.
            continue
        value = _coerce_option(key, option, text)
        if key == CONFIG_OVERRIDES:
            _check_overrides_text(text)
        if option.choices is not None and value not in option.choices:
            choices = ", ".join(str(choice) for choice in option.choices)
            raise ModelSpecError(f"option {key}: expected one of {choices}, got {text!r}")
        out[key] = value
        if option.required and key in missing:
            missing.remove(key)
    if missing:
        key = missing[0]
        option = spec.options[key]
        detail = f": {option.description}" if option.description else ""
        raise ModelSpecError(f"model {spec.key} needs --option {key}=VALUE{detail}")
    return out


def _check_overrides_text(text: str) -> None:
    # Imported here: the format check loads the capsule schema, which only a run with
    # overrides needs.
    from coperceive.models.overrides import OverridesError, parse  # noqa: PLC0415

    try:
        parse(text)
    except OverridesError as exc:
        raise ModelSpecError(f"option {CONFIG_OVERRIDES}: {exc}") from None


def _coerce_option(key: str, option: OptionSpec, text: str) -> object:
    try:
        if option.type == "str":
            return text
        if option.type == "int":
            return int(text)
        if option.type == "float":
            return float(text)
        lowered = text.strip().lower()
        if lowered in ("true", "1", "yes", "on"):
            return True
        if lowered in ("false", "0", "no", "off"):
            return False
        raise ValueError(text)
    except ValueError:
        raise ModelSpecError(f"option {key}: expected {option.type}, got {text!r}") from None


# --- key-path node --------------------------------------------------------------------------


class _Node:
    """One mapping in the manifest, with its key path for error messages."""

    def __init__(self, path: str, payload: object) -> None:
        self.path = path
        if payload is None:
            payload = {}
        if not isinstance(payload, dict):
            raise ModelSpecError(f"{path or '<root>'}: expected a mapping")
        self.payload: dict[str, object] = {str(k): v for k, v in payload.items()}  # type: ignore[union-attr]
        self.seen: set[str] = set()

    def at(self, key: str) -> str:
        return f"{self.path}.{key}" if self.path else key

    def has(self, key: str) -> bool:
        return key in self.payload and self.payload[key] is not None

    def any(self, key: str, *, optional: bool = False) -> object:
        self.seen.add(key)
        if key not in self.payload or self.payload[key] is None:
            if optional:
                return None
            raise ModelSpecError(f"{self.at(key)}: required")
        return self.payload[key]

    def sub(self, key: str, *, optional: bool = False) -> _Node | None:
        value = self.any(key, optional=optional)
        if value is None:
            return None
        return _Node(self.at(key), value)

    def str(self, key: str, *, choices: tuple[str, ...] | None = None) -> str:
        value = self.any(key)
        if not isinstance(value, str) or value == "":
            raise ModelSpecError(f"{self.at(key)}: expected a non-empty string")
        if choices is not None and value not in choices:
            raise ModelSpecError(
                f"{self.at(key)}: expected one of {', '.join(choices)}, got {value!r}"
            )
        return value

    def opt_str(self, key: str, choices: tuple[str, ...] | None = None) -> str | None:
        if not self.has(key):
            self.seen.add(key)
            return None
        return self.str(key, choices=choices)

    def int(self, key: str) -> int:
        value = self.any(key)
        if isinstance(value, bool) or not isinstance(value, int):
            raise ModelSpecError(f"{self.at(key)}: expected an integer")
        return value

    def opt_int(self, key: str, default: int) -> int:
        if not self.has(key):
            self.seen.add(key)
            return default
        return self.int(key)

    def float(self, key: str) -> float:
        value = self.any(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ModelSpecError(f"{self.at(key)}: expected a number")
        return float(value)

    def opt_float(self, key: str, default: float | None) -> float | None:
        if not self.has(key):
            self.seen.add(key)
            return default
        return self.float(key)

    def bool(self, key: str, default: bool | None = None) -> bool:
        if not self.has(key):
            self.seen.add(key)
            if default is None:
                raise ModelSpecError(f"{self.at(key)}: required")
            return default
        value = self.any(key)
        if not isinstance(value, bool):
            raise ModelSpecError(f"{self.at(key)}: expected true or false")
        return value

    def strs(self, key: str, *, optional: bool = False) -> tuple[str, ...]:
        value = self.any(key, optional=optional)
        if value is None:
            return ()
        if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):  # type: ignore[union-attr]
            raise ModelSpecError(f"{self.at(key)}: expected a list of non-empty strings")
        return tuple(str(v) for v in value)  # type: ignore[union-attr]

    def str_map(self, key: str, *, optional: bool = False) -> dict[str, str]:
        node = self.sub(key, optional=optional)
        if node is None:
            return {}
        out: dict[str, str] = {}
        for k in list(node.payload):
            out[k] = node.str(k)
        node.done()
        return out

    def done(self) -> None:
        unknown = sorted(set(self.payload) - self.seen)
        if unknown:
            raise ModelSpecError(f"{self.at(unknown[0])}: unknown key")


# --- section parsers ------------------------------------------------------------------------


def _licence(node: _Node | None) -> Licence:
    assert node is not None
    licence = Licence(
        spdx=node.opt_str("spdx"), notice=node.str("notice"), citation=node.opt_str("citation")
    )
    node.done()
    return licence


def _environment(node: _Node | None) -> Environment:
    assert node is not None
    kinds = [kind for kind in ("conda", "python", "current", "container") if node.has(kind)]
    if len(kinds) != 1:
        raise ModelSpecError(
            f"{node.path}: exactly one of conda, python, current, container is required"
        )
    kind = kinds[0]
    value: str | None = None
    runtime: str | None = None
    if kind == "current":
        if node.bool("current") is not True:
            raise ModelSpecError(f"{node.at('current')}: expected true")
    elif kind == "container":
        sub = node.sub("container")
        assert sub is not None
        value = sub.str("image")
        runtime = sub.str("runtime", choices=("singularity",))
        sub.done()
    else:
        value = node.str(kind)
    environment = Environment(
        kind=kind,
        value=value,
        modules=node.strs("modules", optional=True),
        secrets=node.strs("secrets", optional=True),
        inherit_ld_library_path=node.bool("inherit_ld_library_path", False),
        container_runtime=runtime,
    )
    for secret in environment.secrets:
        check_secret_name(secret, node.at("secrets"))
    for module in environment.modules:
        check_module_name(module, node.at("modules"))
    node.done()
    return environment


def _models(node: _Node | None) -> dict[str, ModelSpec]:
    assert node is not None
    if not node.payload:
        raise ModelSpecError(f"{node.path}: at least one model is required")
    out: dict[str, ModelSpec] = {}
    for key in list(node.payload):
        if not _NAME.fullmatch(key):
            raise ModelSpecError(f"{node.at(key)}: model keys are [a-z0-9_-]+")
        sub = node.sub(key)
        assert sub is not None
        out[key] = _model(key, sub)
    node.done()
    for spec in out.values():
        for dependency in spec.depends_on:
            other = out.get(dependency.model)
            if other is None:
                raise ModelSpecError(
                    f"{node.at(spec.key)}.depends_on: no model {dependency.model!r}"
                )
            if dependency.artifact not in other.outputs.artifacts:
                raise ModelSpecError(
                    f"{node.at(spec.key)}.depends_on: {dependency.model} writes no artifact "
                    f"{dependency.artifact!r}"
                )
    return out


def _model(key: str, node: _Node) -> ModelSpec:
    options = _options(node.sub("options", optional=True))
    spec = ModelSpec(
        key=key,
        description=node.opt_str("description"),
        checkpoint_md5=node.opt_str("checkpoint_md5"),
        inputs=_inputs(node.sub("inputs"), options, key),
        outputs=_outputs(node.sub("outputs")),
        resources=_resources(node.sub("resources")),
        depends_on=_depends_on(node),
        options=options,
        checkpoint=_checkpoint(node.sub("checkpoint", optional=True), options, key),
        zoo=_zoo(node.sub("zoo", optional=True)),
        code=_code(node.sub("code", optional=True), options, key),
    )
    node.done()
    return spec


def _zoo(node: _Node | None) -> ZooEntry | None:
    """The optional ``zoo`` block of a model: every key is required once the block exists."""
    if node is None:
        return None
    title = node.str("title")
    if title != " ".join(title.split()) or not title.isprintable():
        raise ModelSpecError(
            f"{node.at('title')}: expected one line of printable text without leading, "
            "trailing or repeated spaces; it is printed as one cell of `model list`"
        )
    names: dict[str, str] = {}
    for key in ("dataset", "method", "eval_noise"):
        names[key] = node.str(key)
        if not _NAME.fullmatch(names[key]):
            raise ModelSpecError(f"{node.at(key)}: expected [a-z0-9_-]+, got {names[key]!r}")
    fusion = node.str("fusion", choices=FUSION_KINDS)
    node.seen.add("trained_with_noise")
    if "trained_with_noise" not in node.payload:
        raise ModelSpecError(
            f"{node.at('trained_with_noise')}: required; write null when the checkpoint's "
            "config states nothing about training noise"
        )
    entry = ZooEntry(
        title=title,
        dataset=names["dataset"],
        fusion=fusion,
        method=names["method"],
        eval_noise=names["eval_noise"],
        trained_with_noise=_noise_record(
            node.at("trained_with_noise"), node.payload["trained_with_noise"]
        ),
    )
    node.done()
    return entry


def _noise_record(path: str, value: object) -> dict[str, object] | None:
    """``null``, or a flat map of booleans, finite numbers and strings: the shape a child's
    ``configured.trained_with_noise`` has (spec §Protocol), so the two can be compared."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ModelSpecError(f"{path}: expected null or a mapping")
    out: dict[str, object] = {}
    for key, item in cast(dict[object, object], value).items():
        if not isinstance(key, str) or not key:
            raise ModelSpecError(f"{path}: keys are non-empty strings, got {key!r}")
        plain = isinstance(item, (bool, int, str))
        if not plain and not (isinstance(item, float) and math.isfinite(item)):
            raise ModelSpecError(f"{path}.{key}: expected a boolean, a finite number or a string")
        out[key] = item
    return out


def _inputs(node: _Node | None, options: Mapping[str, OptionSpec], model_key: str) -> Inputs:
    assert node is not None
    modalities = node.strs("modalities")
    for modality in modalities:
        if modality not in MODALITIES:
            raise ModelSpecError(
                f"{node.at('modalities')}: expected {', '.join(MODALITIES)}, got {modality!r}"
            )
    agents: tuple[str, ...] | None
    raw_agents = node.any("agents", optional=True)
    if raw_agents is None or raw_agents == "any":
        node.seen.add("agents")
        agents = None
    else:
        agents = node.strs("agents")
        for kind in agents:
            if kind not in AGENT_TYPES:
                raise ModelSpecError(f"{node.at('agents')}: unknown agent type {kind!r}")
    sensors = node.strs("sensors", optional=True) or ("*",)
    frames = node.str("frames", choices=("single", "sequence"))
    raw: list[Template] = []
    for text in node.strs("raw", optional=True):
        try:
            raw.append(Template(text, frozenset({"time_us"})))
        except PathError as exc:
            raise ModelSpecError(f"{node.at('raw')}: {exc}") from None
    roots = node.str_map("raw_agent_roots", optional=True)
    clock_node = node.sub("raw_clock", optional=True)
    clock: tuple[int, int] | None = None
    if clock_node is not None:
        clock = (clock_node.int("scale_us"), clock_node.opt_int("offset_us", 0))
        clock_node.done()
        if clock[0] <= 0:
            raise ModelSpecError(f"{clock_node.at('scale_us')}: expected a positive integer")
    used = {name for template in raw for name in template.placeholders}
    if "frame" in used and clock is None:
        raise ModelSpecError(f"{node.at('raw_clock')}: required when a template uses {{frame}}")
    if "agent_root" in used and not roots:
        raise ModelSpecError(
            f"{node.at('raw_agent_roots')}: required when a template uses {{agent_root}}"
        )
    inputs = Inputs(
        modalities=modalities,
        agents=agents,
        sensors=sensors,
        frames=frames,
        raw=tuple(raw),
        raw_agent_roots=roots,
        raw_clock=clock,
        other_runs=node.bool("other_runs", False),
        frame_inputs=_frame_inputs(node),
        ego=_ego_rule(node.sub("ego", optional=True), agents, options, model_key),
    )
    node.done()
    return inputs


def _frame_inputs(node: _Node) -> tuple[str, ...] | None:
    """``inputs.frame_inputs``: None when the key is absent, so that an empty list (the
    model reads nothing from the frame) stays a statement of its own."""
    if "frame_inputs" in node.payload and node.payload["frame_inputs"] is None:
        # An empty value would otherwise read as "not declared" and only warn.
        raise ModelSpecError(
            f"{node.at('frame_inputs')}: expected a list, got an empty value; write [] for "
            "a model that reads nothing from its frames, or leave the key out"
        )
    if not node.has("frame_inputs"):
        node.seen.add("frame_inputs")
        return None
    kinds = node.strs("frame_inputs")
    for kind in kinds:
        if kind not in FRAME_INPUT_KINDS:
            raise ModelSpecError(
                f"{node.at('frame_inputs')}: expected a list out of "
                f"{', '.join(FRAME_INPUT_KINDS)} (or [] for a model that reads raw files "
                f"itself), got {kind!r}"
            )
    if len(set(kinds)) != len(kinds):
        raise ModelSpecError(f"{node.at('frame_inputs')}: an entry is listed twice")
    return kinds


def _ego_rule(
    node: _Node | None,
    agents: tuple[str, ...] | None,
    options: Mapping[str, OptionSpec],
    model_key: str,
) -> EgoRule | None:
    if node is None:
        return None
    option = node.opt_str("option")
    kind = node.opt_str("first_of_type", AGENT_TYPES)
    node.done()
    if option is None and kind is None:
        raise ModelSpecError(f"{node.path}: give option, first_of_type or both")
    if option is not None:
        declared = options.get(option)
        if declared is None:
            raise ModelSpecError(
                f"{node.at('option')}: model {model_key} declares no option {option!r}"
            )
        if declared.type != "str":
            raise ModelSpecError(
                f"{node.at('option')}: option {option!r} names an agent id, so its type "
                f"must be str, not {declared.type}"
            )
    if kind is not None and agents is not None and kind not in agents:
        raise ModelSpecError(
            f"{node.at('first_of_type')}: {kind!r} is not one of inputs.agents "
            f"({', '.join(agents)}), so no agent of a run could be the ego"
        )
    return EgoRule(option=option, first_of_type=kind)


def _outputs(node: _Node | None) -> Outputs:
    assert node is not None
    sources = node.str_map("sources")
    if not sources:
        raise ModelSpecError(f"{node.at('sources')}: at least one source is required")
    outputs = Outputs(
        categories=node.strs("categories"),
        score_note=node.str("score_note"),
        sources=tuple(sources.items()),
        agent=node.opt_str("agent") or "request",
        artifacts=node.strs("artifacts", optional=True),
        transient_artifacts=node.strs("transient_artifacts", optional=True),
        deterministic=node.bool("deterministic", True),
    )
    for name in outputs.artifacts:
        check_artifact_name(name, node.at("artifacts"))
    for name in outputs.transient_artifacts:
        if name not in outputs.artifacts:
            raise ModelSpecError(
                f"{node.at('transient_artifacts')}: {name!r} is not in outputs.artifacts"
            )
    if outputs.agent != "request" and outputs.agent not in AGENT_TYPES:
        raise ModelSpecError(f"{node.at('agent')}: expected request or an agent type")
    node.done()
    return outputs


def _resources(node: _Node | None) -> Resources:
    assert node is not None
    resources = Resources(
        gpu=node.bool("gpu"),
        memory_gb=node.opt_int("memory_gb", 2),
        cpus=node.opt_int("cpus", 1),
        seconds_per_sample=node.float("seconds_per_sample"),
        staging_seconds=node.opt_float("staging_seconds", 0.0) or 0.0,
        conversion_seconds=node.opt_float("conversion_seconds", 0.0) or 0.0,
        frame_timeout_s=node.opt_float("frame_timeout_s", 600.0) or 600.0,
        run_timeout_s=node.opt_float("run_timeout_s", None),
        grace_s=node.opt_float("grace_s", 10.0) or 10.0,
        slurm_constraint=node.opt_str("slurm_constraint"),
        max_inflight=node.opt_int("max_inflight", 1),
    )
    if resources.slurm_constraint is not None:
        check_slurm_constraint(resources.slurm_constraint, node.at("slurm_constraint"))
    if resources.max_inflight < 1:
        raise ModelSpecError(f"{node.at('max_inflight')}: expected at least 1")
    if resources.cpus < 1 or resources.memory_gb < 1:
        raise ModelSpecError(f"{node.path}: cpus and memory_gb must be at least 1")
    node.done()
    return resources


def _depends_on(node: _Node) -> tuple[Dependency, ...]:
    value = node.any("depends_on", optional=True)
    if value is None:
        return ()
    if not isinstance(value, list):
        raise ModelSpecError(f"{node.at('depends_on')}: expected a list")
    out: list[Dependency] = []
    items = cast(list[object], value)
    for index, item in enumerate(items):
        sub = _Node(f"{node.at('depends_on')}[{index}]", item)
        out.append(Dependency(model=sub.str("model"), artifact=sub.str("artifact")))
        sub.done()
    return tuple(out)


def _options(node: _Node | None) -> dict[str, OptionSpec]:
    if node is None:
        return {}
    out: dict[str, OptionSpec] = {}
    for key in list(node.payload):
        if not _NAME.fullmatch(key):
            raise ModelSpecError(f"{node.at(key)}: option names are [a-z0-9_-]+")
        sub = node.sub(key)
        assert sub is not None
        kind = sub.str("type", choices=OPTION_TYPES)
        # No "default" key: the option is required, and check_options refuses a run that
        # does not give it. A default of null is not a value any option type allows.
        required = not sub.has("default")
        default = sub.any("default", optional=True)
        if not required:
            _check_option_value(sub.at("default"), kind, default)
        choices_raw = sub.any("choices", optional=True)
        choices: tuple[object, ...] | None = None
        if choices_raw is not None:
            if not isinstance(choices_raw, list):
                raise ModelSpecError(f"{sub.at('choices')}: expected a list")
            choices = tuple(choices_raw)  # type: ignore[arg-type]
            for choice in choices:
                _check_option_value(sub.at("choices"), kind, choice)
        out[key] = OptionSpec(
            type=kind,
            default=default,
            choices=choices,
            description=sub.opt_str("description"),
            required=required,
        )
        sub.done()
    node.done()
    return out


def _check_option_value(path: str, kind: str, value: object) -> None:
    ok = (
        (kind == "str" and isinstance(value, str))
        or (kind == "bool" and isinstance(value, bool))
        or (kind == "int" and isinstance(value, int) and not isinstance(value, bool))
        or (kind == "float" and isinstance(value, (int, float)) and not isinstance(value, bool))
    )
    if not ok:
        raise ModelSpecError(f"{path}: expected a {kind}")


def _checkpoint(
    node: _Node | None, options: Mapping[str, OptionSpec], model_key: str
) -> CheckpointSpec | None:
    if node is None:
        return None
    option = node.str("option")
    node.done()
    spec = options.get(option)
    if spec is None:
        raise ModelSpecError(
            f"{node.at('option')}: model {model_key} declares no option {option!r}"
        )
    if spec.type != "str":
        raise ModelSpecError(
            f"{node.at('option')}: option {option!r} names a file path, so its type must "
            f"be str, not {spec.type}"
        )
    return CheckpointSpec(option=option)


def _code(node: _Node | None, options: Mapping[str, OptionSpec], model_key: str) -> CodeSpec | None:
    if node is None:
        return None
    option = node.str("option")
    node.done()
    spec = options.get(option)
    if spec is None or spec.type != "str":
        raise ModelSpecError(
            f"{node.at('option')}: model {model_key} declares no str option {option!r}; the "
            "code option names a clone folder"
        )
    return CodeSpec(option=option)


def code_folder(spec: ModelSpec, options: Mapping[str, object]) -> str:
    """The clone folder a run of ``spec`` with ``options`` names (the option the manifest's
    ``code`` key names, else its default); empty for a model without one or a run without one."""
    if spec.code is None:
        return ""
    value = options.get(spec.code.option, spec.options[spec.code.option].default)
    return value if isinstance(value, str) else ""


def _check_option_refs(models: Mapping[str, ModelSpec], refs: tuple[tuple[str, str], ...]) -> None:
    """``{option:NAME}`` must name an option every model of the manifest declares."""
    for command, name in refs:
        for spec in models.values():
            if name not in spec.options:
                raise ModelSpecError(
                    f"{command}: {{option:{name}}} is not an option of model "
                    f"{spec.key}; declare it under models.{spec.key}.options"
                )


def _commands(node: _Node | None) -> tuple[Commands, tuple[tuple[str, str], ...]]:
    assert node is not None
    batch = _argv(node, "batch")
    has_live = node.has("live")
    live = _argv(node, "live") if has_live else batch
    overrides = _argv(node, CONFIG_OVERRIDES) if node.has(CONFIG_OVERRIDES) else None
    node.done()
    refs = list(_option_refs("commands.batch", batch))
    extra = [("commands.live", live)] if has_live else []
    if overrides is not None:
        extra.append((f"commands.{CONFIG_OVERRIDES}", overrides))
    for command, argv in extra:
        for ref in _option_refs(command, argv):
            if ref not in refs:
                refs.append(ref)
    return Commands(batch=batch, live=live, config_overrides=overrides), tuple(refs)


def _check_config_overrides(models: Mapping[str, ModelSpec], commands: Commands) -> None:
    """A model takes config overrides only through the option and the command together:
    the option is text that is empty by default, and the command checks what it holds."""
    takes = [spec for spec in models.values() if CONFIG_OVERRIDES in spec.options]
    for spec in takes:
        option = spec.options[CONFIG_OVERRIDES]
        if option.type != "str" or option.default != "" or option.choices is not None:
            raise ModelSpecError(
                f"models.{spec.key}.options.{CONFIG_OVERRIDES}: declare it as type str with "
                'default "" and no choices; it holds config overrides (spec §Config overrides)'
            )
    if takes and commands.config_overrides is None:
        raise ModelSpecError(
            f"commands.{CONFIG_OVERRIDES}: required when a model declares the option "
            f"{CONFIG_OVERRIDES}; it checks the overrides against the checkpoint's own config"
        )
    if not takes and commands.config_overrides is not None:
        raise ModelSpecError(
            f"commands.{CONFIG_OVERRIDES}: no model declares the option {CONFIG_OVERRIDES}"
        )


def _train(node: _Node | None) -> TrainSpec | None:
    """The optional top-level ``train`` block (spec §Training)."""
    if node is None:
        return None
    command = _argv(node, "command")
    needs = node.strs("needs", optional=True)
    if len(set(needs)) != len(needs) or any(name not in TRAIN_NEEDS for name in needs):
        raise ModelSpecError(
            f"{node.at('needs')}: expected distinct names from {', '.join(TRAIN_NEEDS)}"
        )
    overrides = node.strs("overrides", optional=True)
    for name in overrides:
        if _CONFIG_SECTION.fullmatch(name) is None:
            raise ModelSpecError(
                f"{node.at('overrides')}: {name!r}: expected top-level config section names "
                "([A-Za-z0-9_]+)"
            )
    resources = node.sub("resources")
    writes = node.sub("writes")
    assert resources is not None and writes is not None
    gpu = resources.bool("gpu")
    cpus, memory_gb = resources.opt_int("cpus", 1), resources.opt_int("memory_gb", 2)
    if cpus < 1 or memory_gb < 1:
        raise ModelSpecError(f"{resources.path}: cpus and memory_gb must be at least 1")
    resources.done()
    checkpoints = writes.str("checkpoints")
    before, marker, after = checkpoints.partition("{epoch}")
    if not marker or _ARTIFACT_NAME.fullmatch(before + "0" + after) is None:
        raise ModelSpecError(
            f"{writes.at('checkpoints')}: expected a file name of [A-Za-z0-9_.-] characters "
            "with {epoch} once, for example ckpt-{epoch}.bin"
        )
    curve = _train_curve(writes.sub("curve"))
    package = _train_package(writes.sub("package", optional=True))
    writes.done()
    node.done()
    return TrainSpec(
        command=command,
        needs=needs,
        overrides=overrides,
        gpu=gpu,
        cpus=cpus,
        memory_gb=memory_gb,
        checkpoints=checkpoints,
        curve=curve,
        package=package,
    )


def _train_package(node: _Node | None) -> TrainPackage | None:
    if node is None:
        return None
    files = node.strs("files", optional=True)
    for name in files:
        if _ARTIFACT_NAME.fullmatch(name) is None or name in {".", ".."}:
            raise ModelSpecError(
                f"{node.at('files')}: {name!r}: expected a file name of [A-Za-z0-9_.-] "
                "characters directly inside the run folder"
            )
    if len(set(files)) != len(files):
        raise ModelSpecError(f"{node.at('files')}: a file is named twice")
    checkpoint_format = node.opt_str("checkpoint_format", choices=("zip",))
    node.done()
    return TrainPackage(files=files, checkpoint_format=checkpoint_format)


def _train_curve(node: _Node | None) -> TrainCurve:
    assert node is not None
    patterns: dict[str, str | None] = {}
    for key, groups, required in (
        ("train_line", ("epoch", "iteration"), True),
        ("term", ("name", "value"), True),
        ("validation_line", ("epoch", "value"), False),
    ):
        text = node.str(key) if required else node.opt_str(key)
        patterns[key] = text
        if text is None:
            continue
        try:
            named = re.compile(text).groupindex
        except re.error as exc:
            raise ModelSpecError(f"{node.at(key)}: not a regular expression: {exc}") from None
        for group in groups:
            if group not in named:
                raise ModelSpecError(
                    f"{node.at(key)}: needs a named group {group!r}, (?P<{group}>...)"
                )
    metric = node.opt_str("validation_metric") or "loss"
    if _METRIC_NAME.fullmatch(metric) is None:
        raise ModelSpecError(f"{node.at('validation_metric')}: expected [a-z0-9_]+")
    epoch_base = node.opt_int("epoch_base", 1)
    if epoch_base not in (0, 1):
        raise ModelSpecError(f"{node.at('epoch_base')}: expected 0 or 1")
    train_line, term = patterns["train_line"], patterns["term"]
    assert train_line is not None and term is not None
    curve = TrainCurve(
        train_line=train_line,
        term=term,
        validation_line=patterns["validation_line"],
        validation_metric=metric,
        better=node.opt_str("better", ("lower", "higher")) or "lower",
        epoch_base=epoch_base,
    )
    node.done()
    return curve


def _option_refs(command: str, argv: tuple[str, ...]) -> tuple[tuple[str, str], ...]:
    """The ``{option:NAME}`` names ``argv`` needs, in first-seen order, one entry each;
    ``command`` is the key path of the argv (``commands.batch``, ``train.command``)."""
    seen: dict[str, str] = {}
    for arg in argv:
        for match in _ARGV_FIELD.finditer(arg):
            field = match.group(1)
            if field.startswith(_OPTION_FIELD_PREFIX):
                name = field[len(_OPTION_FIELD_PREFIX) :]
                seen.setdefault(name, field)
    return tuple((command, name) for name in seen)


def _argv(node: _Node, key: str) -> tuple[str, ...]:
    argv = node.strs(key)
    for arg in argv:
        for match in _ARGV_FIELD.finditer(arg):
            field = match.group(1)
            if field in PLACEHOLDERS:
                continue
            if field.startswith(_OPTION_FIELD_PREFIX):
                name = field[len(_OPTION_FIELD_PREFIX) :]
                if not _NAME.fullmatch(name):
                    raise ModelSpecError(
                        f"{node.at(key)}: {{{field}}}: option names are [a-z0-9_-]+"
                    )
                continue
            raise ModelSpecError(f"{node.at(key)}: unknown placeholder {match.group(0)!r}")
        if "{" in _ARGV_FIELD.sub("", arg) or "}" in _ARGV_FIELD.sub("", arg):
            raise ModelSpecError(f"{node.at(key)}: unbalanced braces in {arg!r}")
    return argv


__all__ = [
    "AGENT_TYPES",
    "CONFIG_OVERRIDES",
    "FRAME_INPUT_KINDS",
    "FUSION_KINDS",
    "GROUP",
    "MODALITIES",
    "PLACEHOLDERS",
    "RAW_PLACEHOLDERS",
    "SPEC_VERSION",
    "TRAIN_NEEDS",
    "CheckpointSpec",
    "CodeSpec",
    "Commands",
    "Dependency",
    "EgoRule",
    "Environment",
    "Inputs",
    "Licence",
    "Manifest",
    "ModelSpec",
    "ModelSpecError",
    "OptionSpec",
    "Outputs",
    "Resources",
    "TrainCurve",
    "TrainPackage",
    "TrainSpec",
    "ZooEntry",
    "check_artifact_name",
    "check_model_key",
    "check_module_name",
    "check_options",
    "check_secret_name",
    "check_slurm_constraint",
    "checkpoint_pattern",
    "code_folder",
    "load_manifest",
    "manifest_sha256",
    "option_text",
    "parse_manifest",
    "render_argv",
    "select_model",
]
