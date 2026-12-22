# SPDX-License-Identifier: Apache-2.0
"""Score one prediction run, the one way ``eval run`` and ``model run --evaluate`` share.

:func:`score_run` resolves the evaluation config exactly as ``coperceive eval run`` does
(``--protocol``, else the config file's ``protocol``, else the ``eval_protocol`` the run
recorded in ``run.json``, else the default), evaluates every scene, and writes
``<predictions>/<run_id>/evaluation.json``: that scoring ran, under which protocol and
config (its SHA-256), with what result (docs/spec/predictions.md, §``evaluation.json``).
The record is written on failure as well, so an older record never outlives a rerun.

With an evaluation preset (``--preset``) the config is the preset's, whatever ``run.json``
recorded, and the preset's id and hash are written beside the config, never inside it: as
``preset`` in ``evaluation.json`` and in every ``metrics.json``. Without one, ``preset`` is
``null``; a config that happens to equal a preset's is not attributed to it.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from coperceive.evaluation.config import (
    ConfigError,
    EvalConfig,
    config_json,
    load_config,
    parse_config,
)
from coperceive.evaluation.evaluate import RunReport, evaluate_run
from coperceive.evaluation.predictions import (
    RUN_FILE,
    PredictionError,
    check_run_id,
    read_run_meta,
)
from coperceive.evaluation.presets import EvalPreset, get_preset
from coperceive.evaluation.report import config_protocol_label

EVALUATION_FILE = "evaluation.json"
RECORD_FORMAT = "coperceive-evaluation"
RECORD_FORMAT_VERSION = 1


@dataclass(frozen=True)
class Scoring:
    """What :func:`score_run` did: the report, the config it scored under, and the
    evaluation preset that config came from (``None`` for a config that is not a preset's)."""

    report: RunReport
    config: EvalConfig
    preset: EvalPreset | None = None

    @property
    def ok(self) -> bool:
        return not self.report.errors


def recorded_protocol(predictions_root: Path, run_id: str) -> str | None:
    """The ``eval_protocol`` that ``run_id``'s ``run.json`` records, if any."""
    try:
        provenance = read_run_meta(predictions_root, run_id).provenance or {}
    except PredictionError:
        # A missing or malformed run.json gets evaluate_run's own message.
        return None
    value = provenance.get("eval_protocol")
    return value if isinstance(value, str) else None


def resolve_config(
    config_path: Path | None,
    protocol: str | None,
    *,
    predictions_root: Path | None = None,
    run_id: str | None = None,
) -> EvalConfig:
    """The config ``eval run`` would use. Without a run to read, the recorded protocol is
    unknown: the config is checked (file, and its agreement with ``--protocol``) only."""
    recorded = None
    if predictions_root is not None and run_id is not None:
        recorded = recorded_protocol(predictions_root, run_id)
    return load_config(config_path, protocol, recorded=recorded)


def resolve_scoring(
    config_path: Path | None,
    protocol: str | None,
    preset_id: str | None,
    *,
    predictions_root: Path | None = None,
    run_id: str | None = None,
) -> tuple[EvalConfig, EvalPreset | None]:
    """The config ``eval run`` would use, and the evaluation preset it came from, if any.

    Without ``preset_id`` this is :func:`resolve_config`. With one, the config is the
    preset's: the ``eval_protocol`` recorded in ``run.json`` does not apply, since naming a
    preset is an explicit choice. ``--protocol`` and ``--config`` may repeat what the preset
    locks; one that says something else is refused, with what to do about it. A config file
    is compared as resolved, on every key: a key it does not state takes its default, so a
    partial file agrees with a preset only where the defaults agree too.
    """
    if preset_id is None:
        config = resolve_config(
            config_path, protocol, predictions_root=predictions_root, run_id=run_id
        )
        return config, None
    preset = get_preset(preset_id)
    locked = config_json(preset.config)
    if protocol is not None:
        implied = parse_config({}, protocol=protocol)
        scopes: dict[str, object] = {
            "ranking_scope": implied.ranking_scope,
            "gt_scope": implied.gt_scope,
        }
        if any(locked[key] != value for key, value in scopes.items()):
            raise ConfigError(
                f"--protocol {protocol} means {_pairs(scopes)}, but evaluation preset "
                f"{preset.id!r} locks {_pairs({key: locked[key] for key in scopes})}. Drop "
                "--protocol to score under the preset, or drop --preset to score under "
                f"--protocol {protocol}."
            )
    if config_path is not None:
        given = config_json(load_config(config_path, protocol))
        differing = {key: given[key] for key in locked if given[key] != locked[key]}
        if differing:
            raise ConfigError(
                f"{config_path} resolves to {_pairs(differing)} (a key the file does not state "
                f"takes its default), but evaluation preset {preset.id!r} locks "
                f"{_pairs({key: locked[key] for key in differing})}. Drop --config to score "
                "under the preset, or drop --preset to score under your own config (the result "
                "is then recorded without an evaluation preset)."
            )
    return preset.config, preset


def _pairs(values: dict[str, object]) -> str:
    return ", ".join(f"{key}: {json.dumps(value)}" for key, value in values.items())


def config_sha256(config: EvalConfig) -> str:
    """SHA-256 of the resolved config as ``metrics.json`` writes it under ``config``
    (canonical JSON: sorted keys, no spaces), so a reader can check one against the other."""
    text = json.dumps(config_json(config), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def score_run(
    scenes_root: Path,
    predictions_root: Path,
    run_id: str,
    *,
    config_path: Path | None,
    protocol: str | None,
    scene_ids: Sequence[str] | None,
    created_utc: str,
    command: str,
    preset: str | None = None,
) -> Scoring:
    """Evaluate ``run_id`` and write its ``evaluation.json``.

    ``preset`` is the id of a built-in evaluation preset (``eval run --preset``); see
    :func:`resolve_scoring`. A user error (bad config, unknown preset, no ``run.json``, ...)
    is written into the record as ``status: failed`` when the run directory exists, then
    raised unchanged.
    """
    check_run_id(run_id)
    try:
        config, chosen = resolve_scoring(
            config_path, protocol, preset, predictions_root=predictions_root, run_id=run_id
        )
        report = evaluate_run(
            scenes_root,
            predictions_root,
            run_id,
            config,
            scene_ids=scene_ids,
            created_utc=created_utc,
            preset=None if chosen is None else chosen.reference,
            record_preset=True,
        )
    except Exception as exc:
        _write_record(
            predictions_root,
            run_id,
            _record(
                run_id,
                command=command,
                created_utc=created_utc,
                config=None,
                preset=None,
                config_path=config_path,
                report=None,
                error=str(exc),
            ),
        )
        raise
    _write_record(
        predictions_root,
        run_id,
        _record(
            run_id,
            command=command,
            created_utc=created_utc,
            config=config,
            preset=chosen,
            config_path=config_path,
            report=report,
            error=None,
        ),
    )
    return Scoring(report=report, config=config, preset=chosen)


def read_record(predictions_root: Path, run_id: str) -> dict[str, object] | None:
    """The run's ``evaluation.json``, or ``None`` when it was never scored."""
    path = predictions_root / check_run_id(run_id) / EVALUATION_FILE
    if not path.is_file():
        return None
    value = json.loads(path.read_text(encoding="utf-8"))
    return value if isinstance(value, dict) else None  # pyright: ignore[reportUnknownVariableType]


def _record(
    run_id: str,
    *,
    command: str,
    created_utc: str,
    config: EvalConfig | None,
    preset: EvalPreset | None,
    config_path: Path | None,
    report: RunReport | None,
    error: str | None,
) -> dict[str, object]:
    if error is not None:
        status = "failed"
    elif report is not None and report.errors:
        status = "errors"
    else:
        status = "ok"
    file_digest = None
    if config_path is not None and config_path.is_file():
        file_digest = hashlib.sha256(config_path.read_bytes()).hexdigest()
    return {
        "format": RECORD_FORMAT,
        "format_version": RECORD_FORMAT_VERSION,
        "run_id": run_id,
        "command": command,
        "created_utc": created_utc,
        "status": status,
        "error": error,
        "protocol": None if config is None else config_protocol_label(config_json(config)),
        "ranking_scope": None if config is None else config.ranking_scope,
        "gt_scope": None if config is None else config.gt_scope,
        "config_sha256": None if config is None else config_sha256(config),
        # Beside the config, never inside it: config_sha256 stays the hash of the config alone.
        "preset": None if preset is None else preset.reference,
        "config_file": None if config_path is None else str(config_path),
        "config_file_sha256": file_digest,
        "evaluated": [] if report is None else list(report.evaluated),
        "skipped": [] if report is None else list(report.skipped),
        "errors": [] if report is None else list(report.errors),
    }


def _write_record(predictions_root: Path, run_id: str, record: dict[str, object]) -> None:
    directory = predictions_root / run_id
    if not (directory / RUN_FILE).is_file():
        return
    (directory / EVALUATION_FILE).write_text(
        json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


__all__ = [
    "EVALUATION_FILE",
    "RECORD_FORMAT",
    "RECORD_FORMAT_VERSION",
    "Scoring",
    "config_sha256",
    "read_record",
    "recorded_protocol",
    "resolve_config",
    "resolve_scoring",
    "score_run",
]
