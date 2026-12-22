# SPDX-License-Identifier: Apache-2.0
"""Built-in evaluation presets: named, locked rule sets for ``eval run --preset``.

An evaluation preset is data (``presets.yaml`` beside this module). It fixes every key of
the evaluation config, declares what the evaluator cannot check (dataset, split, classes,
noise, the lowest prediction score kept), gives a source for every value, and lists where it
deviates from a protocol it stands in for. Its ``sha256`` is the SHA-256 of the canonical
JSON (sorted keys, no spaces) of ``{"id", "config", "requirements"}``: a shipped preset never
changes under its id, and ``tests/test_eval_presets.py`` pins every hash. A result records
the preset beside its config, never inside it (docs/adr/0025-evaluation-presets.md).

The word "preset" alone already means a dataset download preset (``coperceive/catalog``), so
everything a user reads says "evaluation preset".
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from importlib import resources
from types import MappingProxyType
from typing import cast

from coperceive.evaluation.config import (
    DEFAULT_CONFIG,
    ConfigError,
    EvalConfig,
    config_json,
    parse_config,
)

PRESETS_FILE = "presets.yaml"
PRESETS_FORMAT = "coperceive-eval-presets"
PRESETS_VERSION = 1
# The document `coperceive eval presets list --json` prints.
LIST_FORMAT = "coperceive-eval-preset-list"
LIST_VERSION = 1
CONFIG_KEYS = tuple(config_json(DEFAULT_CONFIG))
REQUIREMENT_KEYS = ("dataset", "split", "classes", "noise", "min_prediction_score")
SOURCE_KEYS = ("source", "unverified")
_PRESET_KEYS = (
    "id",
    "title",
    "summary",
    "approximates",
    "config",
    "requirements",
    "sources",
    "deviations",
)
# Lowercase words joined by "-", ending in a version: "coperceive-default-v1".
_ID = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*-v[1-9][0-9]*")


class PresetError(ConfigError):
    """An evaluation preset is unknown, or the presets file is malformed."""


@dataclass(frozen=True)
class Source:
    """Where one locked value comes from, and what about it is not verified."""

    source: str | None
    unverified: str | None


@dataclass(frozen=True)
class EvalPreset:
    id: str
    title: str
    summary: str
    approximates: str | None  # the outside protocol it stands in for; None for our own rules
    config: EvalConfig
    requirements: Mapping[str, object]  # REQUIREMENT_KEYS: declared, not checked
    config_sources: Mapping[str, Source]  # one per CONFIG_KEYS entry
    requirement_sources: Mapping[str, Source]  # one per declared requirement
    deviations: tuple[str, ...]
    sha256: str

    @property
    def reference(self) -> dict[str, str]:
        """The object a result records beside its config: ``{"id", "sha256"}``."""
        return {"id": self.id, "sha256": self.sha256}


def preset_sha256(preset_id: str, config: EvalConfig, requirements: Mapping[str, object]) -> str:
    """SHA-256 of the canonical JSON of ``{"id", "config", "requirements"}``.

    Canonical as ``config_sha256`` is: sorted keys, no spaces. ``config`` is the object
    ``metrics.json`` holds under ``config``, so ``50`` and ``50.0`` in the presets file hash
    alike. Titles, sources and deviations are not hashed: a citation can be corrected without
    changing what a result says it was scored under.
    """
    body = {
        "id": preset_id,
        "config": config_json(config),
        "requirements": requirements_json(requirements),
    }
    text = json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@lru_cache(maxsize=1)
def load_presets() -> tuple[EvalPreset, ...]:
    """Every built-in evaluation preset, in file order."""
    import yaml

    file = resources.files("coperceive.evaluation").joinpath(PRESETS_FILE)
    payload: object = yaml.safe_load(file.read_text(encoding="utf-8"))
    return parse_presets(payload)


def get_preset(preset_id: str) -> EvalPreset:
    """The built-in preset with this id; an unknown id is an error that lists the ids."""
    presets = load_presets()
    for preset in presets:
        if preset.id == preset_id:
            return preset
    raise PresetError(
        f"unknown evaluation preset {preset_id!r}; the built-in ids are "
        f"{', '.join(preset.id for preset in presets)} "
        "(`coperceive eval presets list` describes them)"
    )


def parse_presets(payload: object) -> tuple[EvalPreset, ...]:
    """Validate a decoded presets file. A missing or unknown key is an error that names it."""
    document = _mapping("presets file", payload)
    _keys("presets file", document, ("format", "format_version", "presets"), ("shared",))
    version = document["format_version"]
    known = type(version) is int and version == PRESETS_VERSION
    if document["format"] != PRESETS_FORMAT or not known:
        raise PresetError(
            f"presets file: expected format {PRESETS_FORMAT!r}, format_version {PRESETS_VERSION}"
        )
    items = document["presets"]
    if not isinstance(items, list) or not items:
        raise PresetError("presets: expected a non-empty list of presets")
    presets: list[EvalPreset] = []
    for index, item in enumerate(cast(list[object], items)):
        preset = _preset(f"presets[{index}]", item)
        if any(other.id == preset.id for other in presets):
            raise PresetError(f"presets[{index}].id: {preset.id!r} names two presets")
        presets.append(preset)
    return tuple(presets)


def requirements_json(requirements: Mapping[str, object]) -> dict[str, object]:
    """The requirements as plain JSON, every key present; ``null`` is "not declared"."""
    out: dict[str, object] = {}
    for key in REQUIREMENT_KEYS:
        value = requirements[key]
        out[key] = list(cast(tuple[str, ...], value)) if isinstance(value, tuple) else value
    return out


def preset_document(preset: EvalPreset, *, config_sha256: str) -> dict[str, object]:
    """One preset as ``eval presets show --json`` prints it."""
    return {
        "id": preset.id,
        "title": preset.title,
        "summary": preset.summary,
        "sha256": preset.sha256,
        "approximates": preset.approximates,
        "config": config_json(preset.config),
        "config_sha256": config_sha256,
        "requirements": requirements_json(preset.requirements),
        "sources": {
            "config": _sources_json(preset.config_sources),
            "requirements": _sources_json(preset.requirement_sources),
        },
        "deviations": list(preset.deviations),
    }


def reference_line(reference: Mapping[str, str]) -> str:
    """The line ``eval run`` and ``eval report`` print for a recorded preset reference."""
    return f"evaluation preset: {reference['id']} (sha256 {reference['sha256']})"


def declared_requirements(preset: EvalPreset) -> str | None:
    """``dataset griffin-25m, split val, ...`` for the requirements a preset declares."""
    declared = [
        f"{key.replace('_', ' ')} {_plain(value)}"
        for key, value in requirements_json(preset.requirements).items()
        if value is not None
    ]
    return ", ".join(declared) if declared else None


def render_list(presets: Sequence[EvalPreset]) -> str:
    """The plain-text table of ``eval presets list``."""
    width = max(len(preset.id) for preset in presets)
    count = f"{len(presets)} built-in evaluation presets."
    lines = [
        f"{count} Each one locks every key of the evaluation config.",
        "",
        f"{'id'.ljust(width)}  {'sha256'.ljust(12)}  title",
    ]
    for preset in presets:
        note = " (an approximation: see its deviations)" if preset.approximates else ""
        lines.append(f"{preset.id.ljust(width)}  {preset.sha256[:12]}  {preset.title}{note}")
    lines += [
        "",
        "Show one with its sources: coperceive eval presets show <id>",
        "Score a run under one: coperceive eval run <run_id> --root <scenes> --preset <id>",
    ]
    return "\n".join(lines) + "\n"


def render_show(preset: EvalPreset, *, config_sha256: str) -> str:
    """The plain text of ``eval presets show``: every value with its source."""
    stands_for = preset.approximates or "no outside protocol (Coperceive's own rules)"
    lines = [
        f"evaluation preset: {preset.id}",
        f"title: {preset.title}",
        f"summary: {preset.summary}",
        f"sha256: {preset.sha256} (of the id, the config and the requirements)",
        f"config sha256: {config_sha256} (config_sha256 in evaluation.json)",
        f"approximates: {stands_for}",
        "",
        "config (every key is locked)",
    ]
    config = config_json(preset.config)
    for key in CONFIG_KEYS:
        lines += _value_lines(key, config[key], preset.config_sources[key])
    lines += ["", "requirements (declared; `coperceive eval run` does not check them)"]
    for key, value in requirements_json(preset.requirements).items():
        lines += _value_lines(key, value, preset.requirement_sources.get(key))
    lines += ["", "deviations"]
    lines += [f"  - {text}" for text in preset.deviations] or ["  none"]
    return "\n".join(lines) + "\n"


# --- helpers -----------------------------------------------------------------------


def _value_lines(key: str, value: object, source: Source | None) -> list[str]:
    lines = [f"  {key}: {json.dumps(value)}"]
    if source is None:
        return [*lines, "      not declared"]
    if source.source is not None:
        lines.append(f"      source: {source.source}")
    if source.unverified is not None:
        lines.append(f"      unverified: {source.unverified}")
    return lines


def _plain(value: object) -> str:
    if isinstance(value, list):
        return "/".join(str(item) for item in cast(list[object], value))
    return str(value)


def _sources_json(sources: Mapping[str, Source]) -> dict[str, object]:
    return {
        key: {"source": item.source, "unverified": item.unverified} for key, item in sources.items()
    }


def _preset(path: str, value: object) -> EvalPreset:
    node = _mapping(path, value)
    _keys(path, node, _PRESET_KEYS)
    preset_id = node["id"]
    if not isinstance(preset_id, str) or _ID.fullmatch(preset_id) is None:
        raise PresetError(
            f"{path}.id: expected lowercase letters, digits and '-', ending in a version such "
            f"as '-v1', got {preset_id!r}"
        )
    approximates = _optional_text(f"{path}.approximates", node["approximates"])
    config = _config(f"{path}.config", node["config"])
    requirements = _requirements(f"{path}.requirements", node["requirements"])
    sources = _mapping(f"{path}.sources", node["sources"])
    _keys(f"{path}.sources", sources, ("config", "requirements"))
    declared = [key for key in REQUIREMENT_KEYS if requirements[key] is not None]
    deviations = _texts(f"{path}.deviations", node["deviations"])
    if approximates is not None and not deviations:
        raise PresetError(
            f"{path}.deviations: a preset that approximates another protocol lists where it "
            "deviates from it"
        )
    return EvalPreset(
        id=preset_id,
        title=_text(f"{path}.title", node["title"]),
        summary=_text(f"{path}.summary", node["summary"]),
        approximates=approximates,
        config=config,
        requirements=requirements,
        config_sources=_sources(f"{path}.sources.config", sources["config"], CONFIG_KEYS),
        requirement_sources=_sources(
            f"{path}.sources.requirements", sources["requirements"], declared
        ),
        deviations=deviations,
        sha256=preset_sha256(preset_id, config, requirements),
    )


def _config(path: str, value: object) -> EvalConfig:
    node = _mapping(path, value)
    if "protocol" in node:
        raise PresetError(
            f"{path}: 'protocol' is not a preset key; state ranking_scope and gt_scope instead"
        )
    _keys(path, node, CONFIG_KEYS)
    try:
        return parse_config(node)
    except ConfigError as error:
        raise PresetError(f"{path}.{error}") from None


def _requirements(path: str, value: object) -> Mapping[str, object]:
    node = _mapping(path, value)
    _keys(path, node, REQUIREMENT_KEYS)
    out: dict[str, object] = {}
    for key in ("dataset", "split", "noise"):
        out[key] = _optional_text(f"{path}.{key}", node[key])
    classes = None if node["classes"] is None else _texts(f"{path}.classes", node["classes"])
    if classes is not None and (not classes or len(set(classes)) != len(classes)):
        raise PresetError(f"{path}.classes: expected null or a list of distinct class names")
    out["classes"] = classes
    score = node["min_prediction_score"]
    if score is not None:
        if isinstance(score, bool) or not isinstance(score, (int, float)):
            raise PresetError(f"{path}.min_prediction_score: expected null or a number")
        if not math.isfinite(score):
            raise PresetError(f"{path}.min_prediction_score: expected a finite number")
        score = float(score)
    out["min_prediction_score"] = score
    return MappingProxyType(out)


def _sources(path: str, value: object, keys: Sequence[str]) -> Mapping[str, Source]:
    node = _mapping(path, value)
    _keys(path, node, keys)
    out: dict[str, Source] = {}
    for key in keys:
        entry = _mapping(f"{path}.{key}", node[key])
        _keys(f"{path}.{key}", entry, (), SOURCE_KEYS)
        source, unverified = entry.get("source"), entry.get("unverified")
        if source is None and unverified is None:
            raise PresetError(
                f"{path}.{key}: every value needs a 'source', or an 'unverified' note that "
                "says what would settle it"
            )
        out[key] = Source(
            source=_optional_text(f"{path}.{key}.source", source),
            unverified=_optional_text(f"{path}.{key}.unverified", unverified),
        )
    return MappingProxyType(out)


def _keys(
    path: str, node: Mapping[str, object], required: Sequence[str], optional: Sequence[str] = ()
) -> None:
    unknown = sorted(set(node) - set(required) - set(optional))
    if unknown:
        raise PresetError(f"{path}: unknown key {unknown[0]!r}")
    missing = [key for key in required if key not in node]
    if missing:
        raise PresetError(f"{path}: missing key {missing[0]!r}")


def _mapping(path: str, value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise PresetError(f"{path}: expected a mapping, got {type(value).__name__}")
    out: dict[str, object] = {}
    for key, item in cast(dict[object, object], value).items():
        if not isinstance(key, str):
            raise PresetError(f"{path}: keys are strings, got {key!r}")
        out[key] = item
    return out


def _text(path: str, value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise PresetError(f"{path}: expected non-empty text, got {value!r}")
    return value.strip()


def _optional_text(path: str, value: object) -> str | None:
    return None if value is None else _text(path, value)


def _texts(path: str, value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise PresetError(f"{path}: expected a list of text, got {value!r}")
    return tuple(
        _text(f"{path}[{index}]", item) for index, item in enumerate(cast(list[object], value))
    )


__all__ = [
    "CONFIG_KEYS",
    "LIST_FORMAT",
    "LIST_VERSION",
    "PRESETS_FILE",
    "PRESETS_FORMAT",
    "PRESETS_VERSION",
    "REQUIREMENT_KEYS",
    "EvalPreset",
    "PresetError",
    "Source",
    "declared_requirements",
    "get_preset",
    "load_presets",
    "parse_presets",
    "preset_document",
    "preset_sha256",
    "reference_line",
    "render_list",
    "render_show",
    "requirements_json",
]
