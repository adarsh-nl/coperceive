# SPDX-License-Identifier: Apache-2.0
"""What a run records, set against what an evaluation preset declares.

A preset's ``requirements`` (dataset, split, classes, noise, the lowest prediction score
kept) are labels the evaluator cannot enforce. :func:`check_requirements` sets each declared
one against what ``run.json`` records and answers ``matches``, ``contradicts`` or
``not reported`` (the run records nothing to compare with). Nothing is guessed: a
requirement with no field behind it in ``run.json`` is always ``not reported``. The labels
are never renamed (docs/adr/0025-evaluation-presets.md); the run's metadata is mapped onto
them here:

* ``classes``: ``run.json`` ``categories``, compared as a set; an empty list records no
  class and is ``not reported``;
* ``noise``: the label ``none`` is contradicted by a ``provenance.perturbation`` that turns
  anything on (a nested block counts only when a value inside it is on); otherwise
  ``provenance.eval_noise``, the string a plugin reports, is compared with the label;
* ``dataset``, ``split``, ``min_prediction_score``: no run or scene records them.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import cast

from coperceive.evaluation.config import ConfigError
from coperceive.evaluation.predictions import RunMeta
from coperceive.evaluation.presets import REQUIREMENT_KEYS, EvalPreset, requirements_json

MATCHES = "matches"
CONTRADICTS = "contradicts"
NOT_REPORTED = "not reported"
RESULTS = (MATCHES, CONTRADICTS, NOT_REPORTED)
# The key of ``evaluation.json`` that holds the results, beside ``preset``.
REQUIREMENTS_KEY = "preset_requirements"
STRICT_FLAG = "--strict-requirements"
# The one noise label the shipped presets declare: nothing was added to the model's inputs.
NO_NOISE = "none"
# Keys of a recorded perturbation that say how it is written, not what it changes.
_PERTURBATION_META = ("seed", "format", "format_version")


class RequirementError(ConfigError):
    """A run contradicts a requirement of its evaluation preset, and strict mode is on.

    ``preset`` and ``results`` carry the whole report (the matching and the unreported
    requirements too), so the caller that refuses the run can still print and record it.
    """

    def __init__(
        self, message: str, preset: EvalPreset, results: Sequence[RequirementResult]
    ) -> None:
        super().__init__(message)
        self.preset = preset
        self.results = tuple(results)


@dataclass(frozen=True)
class RequirementResult:
    """One declared requirement of a preset, set against one run."""

    requirement: str  # a key of REQUIREMENT_KEYS
    declared: object  # the label the preset declares, as JSON
    result: str  # one of RESULTS
    recorded: object  # what run.json records for it, as JSON; None when it records nothing
    detail: str  # where the recorded value was read, or why there is none

    def to_json(self) -> dict[str, object]:
        return {
            "requirement": self.requirement,
            "declared": self.declared,
            "result": self.result,
            "recorded": self.recorded,
            "detail": self.detail,
        }


def check_requirements(preset: EvalPreset, meta: RunMeta) -> tuple[RequirementResult, ...]:
    """One result per requirement ``preset`` declares, in the order of ``REQUIREMENT_KEYS``.

    A requirement the preset leaves ``null`` is not declared and gets no result.
    """
    declared = requirements_json(preset.requirements)
    return tuple(
        _CHECKS[key](key, declared[key], meta)
        for key in REQUIREMENT_KEYS
        if declared[key] is not None
    )


def contradicted(results: Sequence[RequirementResult]) -> list[RequirementResult]:
    return [item for item in results if item.result == CONTRADICTS]


def requirement_lines(results: Sequence[RequirementResult]) -> list[str]:
    """``requirement classes car/bicycle/pedestrian: matches (run.json categories: ...)``."""
    return [
        f"requirement {_name(item)} {_plain(item.declared)}: {item.result} ({item.detail})"
        for item in results
    ]


def contradiction_warning(
    preset_id: str, run_id: str, results: Sequence[RequirementResult]
) -> str | None:
    """The ``warning:`` line for a run that contradicts its preset, or ``None``.

    Both ``eval run`` and ``model run --evaluate`` print it, and only ``eval run`` has the
    strict flag, so the line names the whole command and not the bare flag.
    """
    found = contradicted(results)
    if not found:
        return None
    return (
        f"warning: run {run_id!r} contradicts {_count(found)} of evaluation preset "
        f"{preset_id!r} ({', '.join(_name(item) for item in found)}): its numbers were scored "
        "under the preset's rules, but not under what the preset assumes. Score a run that "
        "meets them, or name another evaluation preset; "
        f"`coperceive eval run --preset {preset_id} {STRICT_FLAG}` makes this an error."
    )


def refuse_contradictions(
    preset: EvalPreset, run_id: str, results: Sequence[RequirementResult]
) -> None:
    """Strict mode: raise :class:`RequirementError` when ``results`` holds a contradiction."""
    found = contradicted(results)
    if not found:
        return
    reasons = "; ".join(
        f"{_name(item)}: the preset declares {_plain(item.declared)}, {item.detail}"
        for item in found
    )
    raise RequirementError(
        f"run {run_id!r} contradicts {_count(found)} of evaluation preset {preset.id!r} "
        f"({reasons}), and {STRICT_FLAG} is set, so nothing was scored. Score a run that "
        f"meets them, name another evaluation preset, or drop {STRICT_FLAG} to score with a "
        "warning.",
        preset,
        results,
    )


# --- one check per requirement ---------------------------------------------------------


def _classes(key: str, declared: object, meta: RunMeta) -> RequirementResult:
    recorded = list(meta.categories)
    if not recorded:
        # An import of a file without rows: the run names no class, which is not another
        # class list.
        detail = "run.json categories is an empty list"
        return RequirementResult(key, declared, NOT_REPORTED, None, detail)
    same = set(recorded) == set(cast(list[str], declared))
    detail = f"run.json categories: {', '.join(recorded)}"
    return RequirementResult(key, declared, MATCHES if same else CONTRADICTS, recorded, detail)


def _noise(key: str, declared: object, meta: RunMeta) -> RequirementResult:
    provenance: Mapping[str, object] = meta.provenance or {}
    applied = applied_faults(provenance.get("perturbation"))
    if applied and declared == NO_NOISE:
        detail = f"run.json provenance.perturbation sets {', '.join(sorted(applied))}"
        return RequirementResult(key, declared, CONTRADICTS, {"perturbation": applied}, detail)
    eval_noise = provenance.get("eval_noise")
    if isinstance(eval_noise, str):
        result = MATCHES if eval_noise == declared else CONTRADICTS
        detail = f"run.json provenance.eval_noise: {eval_noise}"
        return RequirementResult(key, declared, result, eval_noise, detail)
    return RequirementResult(
        key,
        declared,
        NOT_REPORTED,
        None,
        "run.json records no provenance.eval_noise and no perturbation that turns anything on",
    )


def applied_faults(perturbation: object) -> dict[str, object]:
    """The fields of a recorded perturbation that turn something on.

    A field is off when it is null, zero, false or empty: a sweep's baseline cell records
    ``pose_noise_xy: 0.0`` and changes nothing. A nested block (faults per agent) is off
    when every value inside it is off.
    """
    if not isinstance(perturbation, Mapping):
        return {}
    return {
        str(name): value
        for name, value in cast(Mapping[object, object], perturbation).items()
        if name not in _PERTURBATION_META and _on(value)
    }


def _on(value: object) -> bool:
    """Whether a recorded perturbation value changes anything, at any depth."""
    if isinstance(value, Mapping):
        return any(_on(item) for item in cast(Mapping[object, object], value).values())
    if isinstance(value, (list, tuple)):
        return any(_on(item) for item in cast(Sequence[object], value))
    return value not in (None, 0, False, "")


def _unrecorded(what: str) -> Callable[[str, object, RunMeta], RequirementResult]:
    def check(key: str, declared: object, _meta: RunMeta) -> RequirementResult:
        return RequirementResult(key, declared, NOT_REPORTED, None, f"run.json has no {what}")

    return check


_CHECKS: Mapping[str, Callable[[str, object, RunMeta], RequirementResult]] = {
    "dataset": _unrecorded("field that names the dataset"),
    "split": _unrecorded("field that names the split"),
    "classes": _classes,
    "noise": _noise,
    "min_prediction_score": _unrecorded("field for the lowest prediction score the run kept"),
}


def _name(item: RequirementResult) -> str:
    return item.requirement.replace("_", " ")


def _count(found: Sequence[RequirementResult]) -> str:
    return "1 requirement" if len(found) == 1 else f"{len(found)} requirements"


def _plain(value: object) -> str:
    if isinstance(value, list):
        return "/".join(str(item) for item in cast(list[object], value))
    return str(value)


__all__ = [
    "CONTRADICTS",
    "MATCHES",
    "NOT_REPORTED",
    "REQUIREMENTS_KEY",
    "RESULTS",
    "STRICT_FLAG",
    "RequirementError",
    "RequirementResult",
    "check_requirements",
    "contradicted",
    "contradiction_warning",
    "refuse_contradictions",
    "requirement_lines",
]
