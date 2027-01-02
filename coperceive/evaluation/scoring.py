# SPDX-License-Identifier: Apache-2.0
"""Score one prediction run, the one way ``eval run`` and ``model run --evaluate`` share.

:func:`score_run` resolves the evaluation config exactly as ``coperceive eval run`` does
(``--protocol``, else the config file's ``protocol``, else the ``eval_protocol`` the run
recorded in ``run.json``, else the default), evaluates every scene, and writes
``<predictions>/<run_id>/evaluation.json``: that scoring ran, under which protocol and
config (its SHA-256), with what result (docs/spec/predictions.md, §``evaluation.json``).
A scoring that fails is recorded too. When the run has the results of an earlier scoring they
stay as they are, and the failure goes beside their record, into ``evaluation.failed.json``.

With an evaluation preset (``--preset``) the config is the preset's, whatever ``run.json``
recorded, and the preset's id and hash are written beside the config, never inside it: as
``preset`` in ``evaluation.json`` and in every ``metrics.json``. Without one, ``preset`` is
``null``; a config that happens to equal a preset's is not attributed to it. The preset's
declared requirements are set against what ``run.json`` records, and the results are written
beside ``preset`` as ``preset_requirements`` (:mod:`coperceive.evaluation.requirements`),
also in the ``failed`` record of a run that strict mode refused for contradicting one.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import cast

from coperceive.evaluation.config import (
    ConfigError,
    EvalConfig,
    config_json,
    load_config,
    parse_config,
)
from coperceive.evaluation.evaluate import RunReport, evaluate_run
from coperceive.evaluation.predictions import (
    EVALUATION_FILE,
    FAILURE_FILE,
    RUN_FILE,
    PredictionError,
    check_run_id,
    read_run_meta,
    replace_file,
)
from coperceive.evaluation.presets import EvalPreset, get_preset
from coperceive.evaluation.report import config_protocol_label
from coperceive.evaluation.requirements import (
    REQUIREMENTS_KEY,
    RequirementError,
    RequirementResult,
    check_requirements,
    refuse_contradictions,
)
from coperceive.scene_fingerprint import Fingerprint, scene_fingerprint

RECORD_FORMAT = "coperceive-evaluation"
RECORD_FORMAT_VERSION = 1


@dataclass(frozen=True)
class Scoring:
    """What :func:`score_run` did: the report, the config it scored under, the evaluation
    preset that config came from (``None`` for a config that is not a preset's), and one
    result per requirement that preset declares."""

    report: RunReport
    config: EvalConfig
    preset: EvalPreset | None = None
    requirements: tuple[RequirementResult, ...] = ()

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
    preset_flag: str = "--preset",
    config_flag: str = "--config",
) -> tuple[EvalConfig, EvalPreset | None]:
    """The config ``eval run`` would use, and the evaluation preset it came from, if any.

    Without ``preset_id`` this is :func:`resolve_config`. With one, the config is the
    preset's: the ``eval_protocol`` recorded in ``run.json`` does not apply, since naming a
    preset is an explicit choice. ``--protocol`` and ``--config`` may repeat what the preset
    locks; one that says something else is refused, with what to do about it. A config file
    is compared as resolved, on every key: a key it does not state takes its default, so a
    partial file agrees with a preset only where the defaults agree too. ``preset_flag`` and
    ``config_flag`` are the names the caller's command gives the two options (``model run``
    says ``--eval-preset`` and ``--eval-config``), so a refusal names flags the user typed.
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
                f"--protocol to score under the preset, or drop {preset_flag} to score under "
                f"--protocol {protocol}."
            )
    if config_path is not None:
        given = config_json(load_config(config_path, protocol))
        differing = {key: given[key] for key in locked if given[key] != locked[key]}
        if differing:
            raise ConfigError(
                f"{config_path} resolves to {_pairs(differing)} (a key the file does not state "
                f"takes its default), but evaluation preset {preset.id!r} locks "
                f"{_pairs({key: locked[key] for key in differing})}. Drop {config_flag} to "
                f"score under the preset, or drop {preset_flag} to score under your own config "
                "(the result is then recorded without an evaluation preset)."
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
    strict_requirements: bool = False,
    fingerprint: Fingerprint = scene_fingerprint,
) -> Scoring:
    """Evaluate ``run_id`` and write its ``evaluation.json``.

    ``preset`` is the id of a built-in evaluation preset (``eval run --preset``); see
    :func:`resolve_scoring`. Its declared requirements are set against ``run.json`` before
    anything is scored; with ``strict_requirements`` a contradicted one stops the scoring.
    A user error (bad config, unknown preset, a contradiction in strict mode, no
    ``run.json``, ...) is written into the record as ``status: failed`` when the run
    directory exists, then raised unchanged. With a :func:`good_record` from before, that
    record and the files it describes stay, and the failure is written to
    ``evaluation.failed.json``; so is a scoring in which a scene failed while the record
    from before is ``ok`` (:func:`replace_earlier`), and one that found no scene with boxes,
    which is then an error too. The record of a strict refusal keeps the
    requirement results, so the report the user asked strictness for is not lost; its
    ``preset`` stays ``null`` like every failed record's, since nothing was scored under it.
    ``fingerprint`` is that of :func:`~coperceive.evaluation.evaluate.evaluate_run`.
    """
    check_run_id(run_id)
    requirements: tuple[RequirementResult, ...] = ()
    try:
        config, chosen = resolve_scoring(
            config_path, protocol, preset, predictions_root=predictions_root, run_id=run_id
        )
        if chosen is not None:
            requirements = check_requirements(chosen, read_run_meta(predictions_root, run_id))
            if strict_requirements:
                refuse_contradictions(chosen, run_id, requirements)
        report = evaluate_run(
            scenes_root,
            predictions_root,
            run_id,
            config,
            scene_ids=scene_ids,
            created_utc=created_utc,
            preset=None if chosen is None else chosen.reference,
            record_preset=True,
            fingerprint=fingerprint,
            before_install=partial(replace_earlier, predictions_root, run_id),
        )
        nothing = not report.evaluated and not report.errors
        if nothing and good_record(predictions_root, run_id) is not None:
            raise PredictionError(
                "no scene of this run was scored: none of the selected scenes has boxes. Run the "
                "model on them first, or select scenes that it has finished"
            )
    except Exception as exc:
        kept = good_record(predictions_root, run_id) is not None
        _write_record(
            predictions_root,
            run_id,
            FAILURE_FILE if kept else EVALUATION_FILE,
            _record(
                run_id,
                command=command,
                created_utc=created_utc,
                config=None,
                preset=None,
                requirements=exc.results if isinstance(exc, RequirementError) else None,
                config_path=config_path,
                report=None,
                error=str(exc),
            ),
        )
        raise
    kept = _keeps_earlier(predictions_root, run_id, report)
    _write_record(
        predictions_root,
        run_id,
        FAILURE_FILE if kept else EVALUATION_FILE,
        _record(
            run_id,
            command=command,
            created_utc=created_utc,
            config=config,
            preset=chosen,
            requirements=None if chosen is None else requirements,
            config_path=config_path,
            report=report,
            error=None,
        ),
    )
    return Scoring(report=report, config=config, preset=chosen, requirements=requirements)


def replace_earlier(predictions_root: Path, run_id: str, report: RunReport) -> bool:
    """The ``before_install`` of ``evaluate_run``: may the files of this scoring replace those
    of an earlier one? Not when a scene failed and the record from before is ``ok``, and not
    when no scene was scored and that record stands for results.

    Otherwise the records go first. A process that is killed between the files then leaves a
    run that is not scored, never a record of other files. A caller that writes no record of its
    own (the robustness sweep without ``--preset``) leaves none that describes ``metrics.json``
    files it did not write.
    """
    if _keeps_earlier(predictions_root, run_id, report):
        return False
    for name in (EVALUATION_FILE, FAILURE_FILE):
        (predictions_root / check_run_id(run_id) / name).unlink(missing_ok=True)
    return True


def _keeps_earlier(predictions_root: Path, run_id: str, report: RunReport) -> bool:
    earlier = good_record(predictions_root, run_id)
    if earlier is None:
        return False
    return not report.evaluated or (bool(report.errors) and earlier["status"] == "ok")


def read_record(predictions_root: Path, run_id: str) -> dict[str, object] | None:
    """The run's ``evaluation.json``, or ``None`` when it was never scored."""
    path = predictions_root / check_run_id(run_id) / EVALUATION_FILE
    if not path.is_file():
        return None
    value = json.loads(path.read_text(encoding="utf-8"))
    return value if isinstance(value, dict) else None  # pyright: ignore[reportUnknownVariableType]


def good_record(predictions_root: Path, run_id: str) -> dict[str, object] | None:
    """The run's ``evaluation.json`` when it stands for results (``ok`` or ``errors``), which a
    scoring that fails must leave alone. ``None`` also for a file that cannot be read."""
    record = _readable(predictions_root, run_id, EVALUATION_FILE)
    return record if record is not None and record.get("status") in ("ok", "errors") else None


def read_failure(predictions_root: Path, run_id: str) -> dict[str, object] | None:
    """The run's ``evaluation.failed.json``: the last scoring, when it failed and the results of
    an earlier one were kept. ``None`` without that one's ``evaluation.json``, and when a later
    scoring wrote it."""
    failure = _readable(predictions_root, run_id, FAILURE_FILE)
    record = _readable(predictions_root, run_id, EVALUATION_FILE)
    if failure is None or record is None:
        return None
    older = str(failure.get("created_utc")) < str(record.get("created_utc"))
    return None if older else failure


def _readable(predictions_root: Path, run_id: str, name: str) -> dict[str, object] | None:
    try:
        path = predictions_root / check_run_id(run_id) / name
        value: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, PredictionError):
        return None
    return cast(dict[str, object], value) if isinstance(value, dict) else None


def _record(
    run_id: str,
    *,
    command: str,
    created_utc: str,
    config: EvalConfig | None,
    preset: EvalPreset | None,
    requirements: Sequence[RequirementResult] | None,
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
    record: dict[str, object] = {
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
    if requirements is not None:
        # Only for a run set against a preset (scored under it, or refused by strict mode):
        # a record of a run scored without one is written as before.
        record[REQUIREMENTS_KEY] = [item.to_json() for item in requirements]
    return record


def _write_record(
    predictions_root: Path, run_id: str, name: str, record: dict[str, object]
) -> None:
    directory = predictions_root / run_id
    if not (directory / RUN_FILE).is_file():
        return
    text = json.dumps(record, indent=2, sort_keys=True) + "\n"
    replace_file(directory / name, lambda path: path.write_text(text, encoding="utf-8"))


__all__ = [
    "EVALUATION_FILE",
    "FAILURE_FILE",
    "RECORD_FORMAT",
    "RECORD_FORMAT_VERSION",
    "Scoring",
    "config_sha256",
    "good_record",
    "read_failure",
    "read_record",
    "recorded_protocol",
    "replace_earlier",
    "resolve_config",
    "resolve_scoring",
    "score_run",
]
