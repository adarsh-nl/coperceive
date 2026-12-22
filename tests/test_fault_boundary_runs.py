# SPDX-License-Identifier: Apache-2.0
"""Whole runs with a fault spec that behaved differently before the plugin contract.

Each test here goes through ``coperceive model run`` (or the library call behind it) with
the shipped manifests and the tests' fake worker, and reads the result back from what the
run wrote. The module imports nothing that the plugin contract added, so the same file runs
against the release before it, where each test fails on an assertion about behaviour:

- a Griffin run with ``--perturb`` got no refusal for the fault (the command of the test
  stops there too, but only because the model's required ``ckpt_root`` option is missing:
  the refusal text is absent);
- a manifest that says nothing about its frame inputs ran without a warning;
- on a scene that lists a roadside unit first, the ego recorded for a model with the
  OpenCOOD plugin's ``inputs`` block was the roadside unit.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from coperceive.cli import main
from coperceive.models.batch import BatchError, RunOptions

from tests.fault_boundary import (
    NOISE,
    SCENE_ID,
    TIMES,
    batch,
    fake_manifest,
    model_run,
    recorded_ego,
    run,
    sent,
    sent_lines,
    shipped_inputs,
    write_scenes,
)

ROOT = Path(__file__).resolve().parents[1]
GRIFFIN = ROOT / "plugins" / "griffin" / "coperceive_griffin_model" / "model.yaml"
OPENCOOD = ROOT / "plugins" / "opencood" / "coperceive_opencood_model" / "model.yaml"
REFUSAL = "reads its inputs from the raw files and nothing from the frames"
REMEDY = "Run this model without a perturbation (no --perturb, no robustness sweep)"


def test_a_griffin_run_with_a_fault_spec_is_refused_before_anything_starts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    scenes, out = write_scenes(tmp_path), tmp_path / "predictions"
    with pytest.raises(SystemExit) as stopped:
        main(
            model_run(
                GRIFFIN, scenes, out, "--model", "early-fusion", "--perturb", "pose_noise_xy=0.2"
            )
        )
    assert stopped.value.code == 1
    error = capsys.readouterr().err
    assert f"model griffin early-fusion {REFUSAL}" in error  # what happened
    assert REMEDY in error  # what to do, worded for both commands
    assert not out.exists()  # no run folder, no work folder, so no child either

    with pytest.raises(SystemExit) as swept:
        main(
            [
                "robustness",
                "sweep",
                "pose_noise_xy: [0.5]\nseeds: [1]",
                "--manifest",
                str(GRIFFIN),
                "--model",
                "vehicle-side",
                "--scenes",
                str(scenes),
                "--out",
                str(out),
            ]
        )
    assert swept.value.code == 1
    error = capsys.readouterr().err
    assert f"model griffin vehicle-side {REFUSAL}" in error and REMEDY in error
    assert not out.exists()

    # The library call behind both commands refuses the same way.
    options = RunOptions(model="vehicle-side", perturbation=NOISE)
    with pytest.raises(BatchError) as caught:
        batch(GRIFFIN, scenes, out, options)
    assert f"model griffin vehicle-side {REFUSAL}" in str(caught.value)
    assert not out.exists()


def test_a_manifest_that_does_not_say_keeps_running_with_one_warning(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    scenes, out = write_scenes(tmp_path), tmp_path / "predictions"
    manifest = fake_manifest(tmp_path, {})
    main(model_run(manifest, scenes, out, "--perturb", "latency_frames=1,seed=3"))
    captured = capsys.readouterr()
    warnings = [line for line in captured.err.splitlines() if line.startswith("warning: ")]
    assert len(warnings) == 1
    assert "does not say what the model reads from a frame (inputs.frame_inputs)" in warnings[0]
    assert "scenes 1 frames 4" in captured.out  # the run went on
    # Such a child gets no key it does not know, and the ego stays the first agent of the run.
    assert not any('"faults"' in line for line in sent_lines(out))
    assert recorded_ego(out) == "rsu"
    # Without a fault spec there is nothing to warn about.
    main(model_run(manifest, scenes, tmp_path / "clean"))
    assert "warning" not in capsys.readouterr().err


def test_the_open_cood_inputs_block_keeps_the_first_vehicle_clean_on_an_rsu_first_scene(
    tmp_path: Path,
) -> None:
    """The ``inputs`` block of the shipped OpenCOOD manifest, served by the fake worker.

    The roadside unit is listed first. The block's ego rule makes the first vehicle the ego
    of the fault spec, so its pose is the stored one in every frame and the roadside unit
    is perturbed like any cooperating agent.
    """
    scenes, out = write_scenes(tmp_path), tmp_path / "predictions"
    manifest = fake_manifest(tmp_path, shipped_inputs(OPENCOOD, "cobevt-lidar-v2xset"))
    run(manifest, scenes, out, perturbation=NOISE)
    assert recorded_ego(out) == "car-a"
    frames = sent(out, "frame")
    assert [frame["time_us"] for frame in frames] == list(TIMES)
    for index, frame in enumerate(frames[1:], start=1):
        # car-a moves one metre per sample along x: its pose is the stored one.
        assert frame["poses"]["car-a"]["tx"] == float(index)
        assert frame["poses"]["car-a"]["ty"] == 0.0
        # The roadside unit stands at (40, -6, 3): its pose carries the noise.
        assert frame["poses"]["rsu"]["tx"] != 40.0 and frame["poses"]["rsu"]["ty"] != -6.0
    (configure,) = sent(out, "configure")
    assert configure["scene_id"] == SCENE_ID
    assert configure["faults"] == {"format_version": 1, "ego_agent_id": "car-a"}
