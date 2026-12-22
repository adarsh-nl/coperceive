# SPDX-License-Identifier: Apache-2.0
"""What a run records, set against what an evaluation preset declares.

Every requirement gets one of three answers: ``matches``, ``contradicts``, or ``not
reported`` when ``run.json`` has nothing to compare with. The run metadata here is written
by hand; no dataset frame and no number from a real run is used.
"""

from __future__ import annotations

from collections.abc import Mapping

import pytest
from coperceive.evaluation.predictions import RunMeta
from coperceive.evaluation.presets import (
    REQUIREMENT_KEYS,
    get_preset,
    load_presets,
    requirements_json,
)
from coperceive.evaluation.requirements import (
    CONTRADICTS,
    MATCHES,
    NOT_REPORTED,
    RESULTS,
    RequirementError,
    RequirementResult,
    check_requirements,
    contradiction_warning,
    refuse_contradictions,
    requirement_lines,
)
from coperceive.robustness import AgentFaults, PerturbationSpec

GRIFFIN = "griffin-25m-acceptance-iou-v1"
OPENCOOD = "opencood-style-v1"
RESULT_KEYS = {"requirement", "declared", "result", "recorded", "detail"}
NO_DATASET = "run.json has no field that names the dataset"
NO_SPLIT = "run.json has no field that names the split"
NO_SCORE = "run.json has no field for the lowest prediction score the run kept"
NO_NOISE = "run.json records no provenance.eval_noise and no perturbation that turns anything on"
# Faults per agent that change nothing: every value is off, at every depth.
AGENTS_OFF: Mapping[str, object] = {"a": {"x": 0.0, "sensors": {"lidar": [0.0, None]}}, "b": {}}


def _meta(
    categories: tuple[str, ...] = ("car", "bicycle", "pedestrian"),
    provenance: Mapping[str, object] | None = None,
) -> RunMeta:
    return RunMeta(
        run_id="run",
        model="fixture",
        score_note="constant",
        categories=categories,
        sources=(("fused", "fixture"),),
        created_utc="2026-12-22T00:00:00Z",
        provenance=provenance,
    )


def _by_name(preset_id: str, meta: RunMeta) -> dict[str, RequirementResult]:
    return {item.requirement: item for item in check_requirements(get_preset(preset_id), meta)}


def test_every_declared_requirement_gets_one_result_and_keeps_its_label() -> None:
    """One result per declared requirement, in the preset's key order, with the label as the
    preset writes it: the labels are hashed, so a check never renames one."""
    for preset in load_presets():
        declared = requirements_json(preset.requirements)
        results = check_requirements(preset, _meta())
        expected = [key for key in REQUIREMENT_KEYS if declared[key] is not None]
        assert [item.requirement for item in results] == expected, preset.id
        for item in results:
            assert item.result in RESULTS, (preset.id, item)
            assert item.declared == declared[item.requirement], (preset.id, item)
            assert item.detail.startswith("run.json "), (preset.id, item)
            assert set(item.to_json()) == RESULT_KEYS
    # A preset that declares nothing has nothing to compare.
    assert check_requirements(get_preset("coperceive-default-v1"), _meta()) == ()
    assert check_requirements(get_preset("coperceive-legacy-v1"), _meta()) == ()


def test_a_run_that_records_what_the_preset_declares_matches() -> None:
    # The order of run.json categories does not matter; the plugin's own noise report does.
    meta = _meta(("pedestrian", "car", "bicycle"), {"eval_noise": "none"})
    results = _by_name(GRIFFIN, meta)
    assert results["classes"].result == MATCHES
    assert results["classes"].recorded == ["pedestrian", "car", "bicycle"]
    assert results["noise"].result == MATCHES
    assert results["noise"].recorded == "none"
    assert results["noise"].detail == "run.json provenance.eval_noise: none"
    assert contradiction_warning(GRIFFIN, "run", list(results.values())) is None
    refuse_contradictions(get_preset(GRIFFIN), "run", list(results.values()))
    opencood = _by_name(OPENCOOD, _meta(("vehicle",), {"eval_noise": "none"}))
    assert opencood["classes"].result == MATCHES


def test_a_run_that_records_something_else_contradicts() -> None:
    results = _by_name(GRIFFIN, _meta(("car", "truck"), {"eval_noise": "gaussian"}))
    assert results["classes"].result == CONTRADICTS
    assert results["classes"].recorded == ["car", "truck"]
    assert results["classes"].detail == "run.json categories: car, truck"
    assert results["noise"].result == CONTRADICTS
    assert results["noise"].recorded == "gaussian"
    # A perturbation that turns something on contradicts `noise: none`, whatever the plugin
    # says about its own inputs: the run was not made noise-free.
    perturbed = {
        "eval_noise": "none",
        "perturbation": {"seed": 3, "pose_noise_xy": 0.5, "latency_frames": None},
    }
    noise = _by_name(GRIFFIN, _meta(provenance=perturbed))["noise"]
    assert noise.result == CONTRADICTS
    assert noise.recorded == {"perturbation": {"pose_noise_xy": 0.5}}
    assert noise.detail == "run.json provenance.perturbation sets pose_noise_xy"
    capped = {"perturbation": {"seed": 0, "max_agents": 1, "packet_loss": 0.0}}
    assert _by_name(OPENCOOD, _meta(provenance=capped))["noise"].result == CONTRADICTS
    # Per-agent faults (a later spec version) are a perturbation too: one value that is on,
    # at any depth of the block, is enough.
    agents = {"perturbation": {"format_version": 2, "seed": 0, "agents": {"a": {"x": 1.0}}}}
    assert _by_name(GRIFFIN, _meta(provenance=agents))["noise"].result == CONTRADICTS
    nested = {"seed": 0, "agents": {"a": {"x": 0.0}, "b": {"sensors": {"lidar": [0.0, 0.2]}}}}
    noise = _by_name(GRIFFIN, _meta(provenance={"perturbation": nested}))["noise"]
    assert noise.result == CONTRADICTS
    assert noise.detail == "run.json provenance.perturbation sets agents"


@pytest.mark.parametrize(
    "provenance",
    [
        None,
        {},
        {"plugin": "fixture", "options": {"min_score": 0.05}},
        # A sweep's baseline cell: every field off, so nothing was perturbed, and the run
        # still does not say that its inputs were noise-free.
        {"perturbation": {"seed": 7, "pose_noise_xy": 0.0, "latency_frames": 0}},
        {"perturbation": {"seed": 7, "max_agents": None, "agent_dropout": None}},
        # A nested block whose values are all off changes nothing either, however deep.
        {"perturbation": {"format_version": 2, "seed": 7, "agents": AGENTS_OFF}},
        {"eval_noise": None},
    ],
)
def test_a_run_that_records_nothing_is_not_reported(
    provenance: Mapping[str, object] | None,
) -> None:
    """Nothing is guessed: no field, no answer. An imported run has no provenance at all."""
    results = _by_name(GRIFFIN, _meta(provenance=provenance))
    assert results["noise"].result == NOT_REPORTED
    assert results["noise"].recorded is None
    for name in ("dataset", "split", "min_prediction_score"):
        # No run or scene records these today, whatever else run.json holds: a plugin's own
        # option (here min_score) is not read as the lowest score kept.
        assert results[name].result == NOT_REPORTED, name
        assert results[name].recorded is None, name
    assert results["dataset"].detail == NO_DATASET
    assert results["split"].detail == NO_SPLIT


def test_an_off_perturbation_does_not_hide_the_plugins_noise_report() -> None:
    off = {"eval_noise": "none", "perturbation": {"seed": 1, "pose_noise_xy": 0.0}}
    assert _by_name(GRIFFIN, _meta(provenance=off))["noise"].result == MATCHES
    nested_off = {"eval_noise": "none", "perturbation": {"agents": {"a": {"x": 0.0}}}}
    assert _by_name(GRIFFIN, _meta(provenance=nested_off))["noise"].result == MATCHES


def test_a_recorded_per_agent_fault_spec_contradicts_noise_none() -> None:
    """The per-agent fault spec as ``run.json`` records it (``PerturbationSpec.to_json``,
    docs/spec/perturbations.md): a fault of one named agent under ``agents`` is a
    perturbation, and the spec's own ``format`` and ``format_version`` keys are not."""
    faults = AgentFaults(pose_offset_x=-0.5, sensor_dropout=(("lidar", 0.25),))
    recorded = PerturbationSpec(seed=3, agents=(("agent-b", faults),)).to_json()
    assert recorded["format_version"] == 2 and recorded["pose_noise_xy"] is None
    with_faults = {"eval_noise": "none", "perturbation": recorded}
    noise = _by_name(GRIFFIN, _meta(provenance=with_faults))["noise"]
    assert noise.result == CONTRADICTS
    assert noise.detail == "run.json provenance.perturbation sets agents"
    assert noise.recorded == {"perturbation": {"agents": recorded["agents"]}}
    # A block without any fault is dropped when the spec is built, so what is recorded is
    # the flat object of a run that changed nothing: the plugin's own report is compared.
    empty = PerturbationSpec(seed=3, agents=(("agent-b", AgentFaults(pose_offset_x=0.0)),))
    assert "agents" not in empty.to_json() and "format" not in empty.to_json()
    without_faults = {"eval_noise": "none", "perturbation": empty.to_json()}
    assert _by_name(GRIFFIN, _meta(provenance=without_faults))["noise"].result == MATCHES
    silent = _by_name(GRIFFIN, _meta(provenance={"perturbation": empty.to_json()}))
    assert silent["noise"].result == NOT_REPORTED


@pytest.mark.parametrize("preset_id", [GRIFFIN, OPENCOOD])
def test_an_empty_class_list_is_not_reported(preset_id: str) -> None:
    """A run imported from a file without rows names no class. That is nothing to compare
    with, not another class list, so it is never an error in strict mode either."""
    results = check_requirements(get_preset(preset_id), _meta(()))
    classes = next(item for item in results if item.requirement == "classes")
    assert classes.result == NOT_REPORTED and classes.recorded is None
    assert classes.detail == "run.json categories is an empty list"
    assert contradiction_warning(preset_id, "run", results) is None
    refuse_contradictions(get_preset(preset_id), "run", results)


def test_the_lines_and_the_warning_name_each_requirement() -> None:
    results = check_requirements(get_preset(GRIFFIN), _meta(("car", "truck")))
    expected = (
        ("dataset griffin-25m", NOT_REPORTED, NO_DATASET),
        ("split val", NOT_REPORTED, NO_SPLIT),
        ("classes car/bicycle/pedestrian", CONTRADICTS, "run.json categories: car, truck"),
        ("noise none", NOT_REPORTED, NO_NOISE),
        ("min prediction score 0.05", NOT_REPORTED, NO_SCORE),
    )
    assert requirement_lines(results) == [
        f"requirement {label}: {result} ({detail})" for label, result, detail in expected
    ]
    assert requirement_lines(results)[1] == f"requirement split val: not reported ({NO_SPLIT})"
    warning = contradiction_warning(GRIFFIN, "det-v1", results)
    assert warning is not None and warning.startswith("warning: run 'det-v1' contradicts ")
    assert f"1 requirement of evaluation preset '{GRIFFIN}' (classes)" in warning
    # What happened, and what to do about it.
    assert "not under what the preset assumes" in warning
    assert "Score a run that meets them, or name another evaluation preset" in warning
    # The line is printed by `model run --evaluate` too, which has no strict flag: it names
    # the command that has one.
    strict = f"`coperceive eval run --preset {GRIFFIN} --strict-requirements` makes this an error"
    assert warning.endswith(f"; {strict}.")
    assert "\n" not in warning


def test_strict_mode_refuses_a_contradiction_and_nothing_else() -> None:
    not_reported = check_requirements(get_preset(GRIFFIN), _meta())
    assert {item.result for item in not_reported} == {MATCHES, NOT_REPORTED}
    refuse_contradictions(get_preset(GRIFFIN), "run", not_reported)
    lossy = _meta(("car",), {"perturbation": {"packet_loss": 0.3}})
    both = check_requirements(get_preset(GRIFFIN), lossy)
    with pytest.raises(RequirementError) as caught:
        refuse_contradictions(get_preset(GRIFFIN), "run", both)
    # The error carries the whole report, so the caller can still print and record it.
    assert caught.value.preset == get_preset(GRIFFIN)
    assert caught.value.results == both and len(both) == 5
    message = str(caught.value)
    assert f"run 'run' contradicts 2 requirements of evaluation preset '{GRIFFIN}'" in message
    classes = "classes: the preset declares car/bicycle/pedestrian, run.json categories: car"
    noise = "noise: the preset declares none, run.json provenance.perturbation sets packet_loss"
    assert classes in message and noise in message
    assert "--strict-requirements is set, so nothing was scored" in message
    assert "drop --strict-requirements to score with a warning" in message
