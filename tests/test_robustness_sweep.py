# SPDX-License-Identifier: Apache-2.0
"""``coperceive robustness sweep``: grid validation, the demo end-to-end sweep, Slurm.

The end-to-end test uses ``coperceive.demo.create`` and the sweep fixture plugin
(``tests/fake_model_plugin/sweep-model.yaml``, whose ``degrade`` model reports the
ground truth in the pose the frame received, so pose noise moves the boxes by exactly
the noise). Its numbers are demo/fixture numbers, not model results.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest
from coperceive.cli import main
from coperceive.demo import DemoScene, create
from coperceive.evaluation import evaluate
from coperceive.evaluation.evaluate import EvaluationError, SceneEvaluation
from coperceive.evaluation.presets import get_preset
from coperceive.evaluation.schemautil import SchemaError, validate_schema
from coperceive.evaluation.scoring import config_sha256, read_record
from coperceive.models.spec import Manifest, load_manifest, select_model
from coperceive.robustness.sweep import (
    DEFAULT_MAX_CELLS,
    EvalChoice,
    SweepError,
    SweepOptions,
    check_cell_limit,
    default_eval,
    load_grid,
    preset_eval,
    run_id_for,
    run_sweep,
)
from coperceive.store import write_scene

from tests.cooperative import cooperative_scene
from tests.fake_model_plugin import MANIFEST as FAKE

ROOT = Path(__file__).parents[1]
SWEEP_MANIFEST = Path(__file__).parent / "fake_model_plugin" / "sweep-model.yaml"
SCHEMA = cast(
    dict[str, object],
    json.loads((ROOT / "docs/spec/robustness-sweep.schema.json").read_text(encoding="utf-8")),
)

DEMO_GRID = """
pose_noise_xy: [0.0, 1.0]
latency_frames: [0, 1]
seeds: [0, 1]
"""


@pytest.fixture(scope="module")
def demo(tmp_path_factory: pytest.TempPathFactory) -> DemoScene:
    """One demo scene for the whole module: it is deterministic and not cheap to write."""
    return create(tmp_path_factory.mktemp("demo-sweep") / "demo", seed=0)


@pytest.fixture
def coop(tmp_path: Path) -> Path:
    """A four-frame three-agent scene; enough for the grid and Slurm tests, cheap."""
    scenes = tmp_path / "scenes"
    write_scene(replace(cooperative_scene(), scene_id="coop"), scenes / "coop")
    return scenes


# --- helpers --------------------------------------------------------------------------


def _obj(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise AssertionError(f"expected a JSON object, got {type(value).__name__}")
    return {str(key): item for key, item in cast(dict[object, object], value).items()}


def _arr(value: object) -> list[object]:
    if not isinstance(value, list):
        raise AssertionError(f"expected a JSON array, got {type(value).__name__}")
    return list(cast(list[object], value))


def _document(out: Path) -> dict[str, object]:
    return _obj(json.loads((out / "sweep.json").read_text(encoding="utf-8")))


def _options(
    scenes: Path,
    out: Path,
    definition: str,
    *,
    force: bool = False,
    cache: bool = True,
    evals: tuple[EvalChoice, ...] = (default_eval(),),
    manifest: Manifest | None = None,
    run_id: str = "sweep",
) -> SweepOptions:
    return SweepOptions(
        manifest=load_manifest(SWEEP_MANIFEST) if manifest is None else manifest,
        scenes=scenes,
        out=out,
        run_id=run_id,
        grid=load_grid(definition),
        evals=evals,
        force=force,
        cache=cache,
    )


def _map_at(cells: list[object], *, eval_name: str = "default", **fields: object) -> float:
    for item in cells:
        cell = _obj(item)
        spec = _obj(cell["spec"])
        if all(spec[key] == value for key, value in fields.items()):
            display = _obj(_obj(_obj(cell["eval"])[eval_name])["mAP_display"])
            return float(cast(float, display["value"]))
    raise AssertionError(f"no cell with {fields}")


# --- the grid definition --------------------------------------------------------------


@pytest.mark.parametrize(
    ("definition", "message"),
    [
        ("", "empty"),
        ("[]", "must be a mapping"),
        ("nope: [1]", "unknown sweep key"),
        ("seedz: [0]", "unknown sweep key"),
        ("pose_noise_xy: []", "has no values"),
        ("pose_noise_xy: [0, 0.0]", "repeats the value"),
        ("pose_noise_xy: [-1]", "pose_noise_xy"),
        ("photon_density: [1]", "unknown sweep key"),
        ("packet_loss: [2]", "packet_loss"),
        ("agent_dropout: [1.5]", "agent_dropout"),
        ("latency_frames: [0.5]", "latency_frames"),
        ("latency_ms: [-2]", "latency_ms"),
        ("max_agents: [0]", "max_agents"),
        ("pose_noise_yaw: [-1]", "pose_noise_yaw"),
        ("seeds: [-1]\npose_noise_xy: [0]", "negative"),
        ("seeds: []\npose_noise_xy: [0]", "has no values"),
        ("seeds: [0, 0]\npose_noise_xy: [0]", "repeated"),
        ("seeds: [0.5]\npose_noise_xy: [0]", "not an integer"),
        ("seeds: [0]", "no perturbation axes"),
    ],
)
def test_a_bad_definition_is_refused(definition: str, message: str) -> None:
    with pytest.raises(SweepError, match=message):
        load_grid(definition)


def test_values_and_seeds_are_sorted_into_a_canonical_order() -> None:
    grid = load_grid("pose_noise_xy: [0.5, 0.2]\nlatency_frames: [1, 0]\nseeds: [2, 0]")
    # The axes follow the perturbation order, not the YAML order; values and seeds ascend.
    assert [axis.name for axis in grid.axes] == ["latency_frames", "pose_noise_xy"]
    assert grid.axes[0].values == (0, 1)
    assert grid.axes[1].values == (0.2, 0.5)
    assert grid.seeds == (0, 2)
    assert grid.combination_count == 4 and grid.cell_count == 8
    cells = grid.cells()
    assert [cell.index for cell in cells] == list(range(8))
    assert cells[0].spec.canonical() == "latency_frames=0,pose_noise_xy=0.2,seed=0"
    assert cells[1].spec.canonical() == "latency_frames=0,pose_noise_xy=0.2,seed=2"
    assert cells[-1].spec.canonical() == "latency_frames=1,pose_noise_xy=0.5,seed=2"


def test_the_cell_limit_counts_combinations_times_seeds() -> None:
    grid = load_grid("pose_noise_xy: [0, 0.5, 1]\nlatency_frames: [0, 1, 2]\nseeds: [0, 1]")
    assert grid.combination_count == 9 and grid.cell_count == 18
    with pytest.raises(SweepError, match=r"18 cells \(9 perturbation combinations x 2 seeds\)"):
        check_cell_limit(grid, 17)
    with pytest.raises(SweepError, match=r"\(2 perturbation combinations x 1 seed\)"):
        check_cell_limit(load_grid("pose_noise_xy: [0, 0.5]"), 1)
    check_cell_limit(grid, DEFAULT_MAX_CELLS)


def test_the_scene_split_is_part_of_the_cell_run_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = load_manifest(SWEEP_MANIFEST)
    model = select_model(manifest, None)
    grid = load_grid("pose_noise_xy: [0.5]")
    spec = grid.cells()[0].spec

    def options(scenes: Path) -> SweepOptions:
        return SweepOptions(
            manifest=manifest,
            scenes=scenes,
            out=tmp_path / "out",
            run_id="sweep",
            grid=grid,
            evals=(default_eval(),),
        )

    split_a = options(tmp_path / "split-a")
    assert run_id_for(split_a, model, spec) == run_id_for(split_a, model, spec)
    assert run_id_for(split_a, model, spec) != run_id_for(
        options(tmp_path / "split-b"), model, spec
    )
    # The resolved root is in the digest, so a relative spelling of the same split matches.
    monkeypatch.chdir(tmp_path)
    assert run_id_for(options(Path("split-a")), model, spec) == run_id_for(split_a, model, spec)


def test_cli_refuses_a_grid_over_the_cell_limit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "out"
    argv = [
        "robustness",
        "sweep",
        DEMO_GRID,
        "--manifest",
        str(SWEEP_MANIFEST),
        "--scenes",
        str(tmp_path / "missing"),
        "--out",
        str(out),
        "--max-cells",
        "4",
    ]
    with pytest.raises(SystemExit) as info:
        main(argv)
    assert info.value.code == 1
    error = capsys.readouterr().err
    assert "8 cells (4 perturbation combinations x 2 seeds)" in error
    assert "--max-cells" in error
    assert not out.exists()  # nothing is attempted for a refused grid


def _refused_definition(definition: str, tmp_path: Path, max_cells: str) -> None:
    """``robustness sweep`` with ``definition`` is refused with exit code 1."""
    argv = [
        "robustness",
        "sweep",
        definition,
        "--manifest",
        str(SWEEP_MANIFEST),
        "--scenes",
        str(tmp_path / "missing"),
        "--out",
        str(tmp_path / "out"),
        "--max-cells",
        max_cells,
    ]
    with pytest.raises(SystemExit) as info:
        main(argv)
    assert info.value.code == 1


def test_cli_reads_a_definition_longer_than_a_file_name_as_the_definition(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Text the system cannot look up as a file (one name over 255 bytes, as the desktop
    app passes a long sweep inline) is the definition itself: it reaches the cell limit
    instead of failing on the name."""
    values = ", ".join(f"{index / 40:.3f}" for index in range(1, 49))
    definition = f"pose_noise_xy: [{values}]\nseeds: [0]"
    assert len(definition.encode("utf-8")) > 255 and "/" not in definition
    _refused_definition(definition, tmp_path, "4")
    error = capsys.readouterr().err
    assert "48 cells (48 perturbation combinations x 1 seed)" in error, error
    assert "File name too long" not in error
    assert not (tmp_path / "out").exists()


def test_cli_never_reads_a_definition_that_starts_with_a_brace_from_a_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Text that starts with ``{`` is the definition even when a file of that name exists
    in the working folder: here the text is not YAML, and the file's 2-cell grid would
    have been refused by the cell limit instead."""
    monkeypatch.chdir(tmp_path)
    text = "{not a sweep"
    (tmp_path / text).write_text("pose_noise_xy: [0, 1]\nseeds: [0]\n", encoding="utf-8")
    _refused_definition(text, tmp_path, "1")
    error = capsys.readouterr().err
    assert "the sweep definition is not YAML" in error, error
    assert "over the limit" not in error


def test_a_bad_scene_split_is_refused(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    argv = [
        "robustness",
        "sweep",
        "pose_noise_xy: [0]",
        "--manifest",
        str(SWEEP_MANIFEST),
        "--scenes",
        str(tmp_path / "missing"),
        "--out",
        str(tmp_path / "out"),
    ]
    with pytest.raises(SystemExit) as info:
        main(argv)
    assert info.value.code == 1
    assert "not a directory" in capsys.readouterr().err


# --- end to end on the demo scene ----------------------------------------------------


def test_sweep_end_to_end_on_the_demo_scene(
    demo: DemoScene,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    out = tmp_path / "out"
    argv = [
        "robustness",
        "sweep",
        DEMO_GRID,
        "--manifest",
        str(SWEEP_MANIFEST),
        "--scenes",
        str(demo.scenes),
        "--out",
        str(out),
        "--run-id",
        "demo",
    ]
    main(argv)
    printed = capsys.readouterr().out
    assert f"wrote {out / 'sweep.json'}" in printed
    assert "cells 8 (4 perturbation combinations x 2 seeds), eval 1" in printed

    document = _document(out)
    validate_schema(document, SCHEMA)
    assert _obj(document["model"])["model"] == "degrade"
    assert _obj(document["dataset"])["scenes_root"] == str(demo.scenes)
    grid = _obj(document["grid"])
    assert grid["cells"] == 8 and grid["combinations"] == 4
    cells = _arr(document["cells"])
    run_ids = [_obj(cell)["run_id"] for cell in cells]
    assert len(set(run_ids)) == 8
    assert [_obj(cell)["canonical"] for cell in cells] == [
        "latency_frames=0,pose_noise_xy=0,seed=0",
        "latency_frames=0,pose_noise_xy=0,seed=1",
        "latency_frames=0,pose_noise_xy=1,seed=0",
        "latency_frames=0,pose_noise_xy=1,seed=1",
        "latency_frames=1,pose_noise_xy=0,seed=0",
        "latency_frames=1,pose_noise_xy=0,seed=1",
        "latency_frames=1,pose_noise_xy=1,seed=0",
        "latency_frames=1,pose_noise_xy=1,seed=1",
    ]
    for item in cells:
        run_id = str(_obj(item)["run_id"])
        assert (out / run_id / "run.json").is_file()
        assert (out / run_id / "demo-junction" / "boxes.parquet").is_file()

    # The fixture is built to degrade deterministically with pose noise: exact ground
    # truth (mAP 1) with no noise, strictly lower with 1 m of noise, for both seeds.
    for seed in (0, 1):
        clean = _map_at(cells, latency_frames=0, pose_noise_xy=0, seed=seed)
        noisy = _map_at(cells, latency_frames=0, pose_noise_xy=1, seed=seed)
        assert clean == pytest.approx(1.0)
        assert noisy < clean

    # Aggregates are the mean and sample standard deviation over the two seeds.
    aggregates = _arr(document["aggregates"])
    assert len(aggregates) == 4
    clean_combo = next(
        _obj(item)
        for item in aggregates
        if _obj(_obj(item)["spec"])["latency_frames"] == 0
        and _obj(_obj(item)["spec"])["pose_noise_xy"] == 0.0
    )
    stats = _obj(_obj(_obj(_obj(clean_combo["eval"])["default"])["mAP_display"]))
    assert stats["n"] == 2
    assert float(cast(float, stats["mean"])) == pytest.approx(1.0)
    assert float(cast(float, stats["std"])) == pytest.approx(0.0)
    # Two seeds draw different noise, so the noisy combination has a non-zero sample std.
    noisy_combo = next(
        _obj(item)
        for item in aggregates
        if _obj(_obj(item)["spec"])["latency_frames"] == 0
        and _obj(_obj(item)["spec"])["pose_noise_xy"] == 1.0
    )
    noisy_stats = _obj(_obj(_obj(_obj(noisy_combo["eval"])["default"])["mAP_display"]))
    assert noisy_stats["n"] == 2
    assert float(cast(float, noisy_stats["mean"])) < 1.0
    assert float(cast(float, noisy_stats["std"])) > 0.0

    # Charts: mAP against each swept axis with the other axis at its neutral value 0.
    charts = [_obj(item) for item in _arr(document["charts"])]
    assert {chart["axis"] for chart in charts} == {"latency_frames", "pose_noise_xy"}
    pose = next(chart for chart in charts if chart["axis"] == "pose_noise_xy")
    assert pose["eval"] == "default" and pose["metric"] == "mAP@0.5 all"
    points = [_obj(point) for point in _arr(pose["points"])]
    assert [point["value"] for point in points] == [0.0, 1.0]
    baseline = _obj(pose["baseline"])
    assert float(cast(float, baseline["mean"])) == pytest.approx(1.0)

    # A plain re-run reuses each cell's run directory without model work: every scene is
    # already written, so the batch reports it skipped and runs no frame and no child.
    before = (out / "sweep.json").read_bytes()
    one_cell = "latency_frames: [0]\npose_noise_xy: [1.0]\nseeds: [0]"
    reused = run_sweep(_options(demo.scenes, out, one_cell, run_id="demo"))
    reused_report = reused.cells[0].report
    assert reused_report.status == "complete"
    assert reused_report.skipped == ("demo-junction",) and reused_report.completed == ()
    assert reused_report.frames_run == 0 and reused_report.cache_hits == 0

    # A forced re-run answers every scene from the per-scene cache (no frames, no fresh
    # child) and the document does not move.
    single = run_sweep(_options(demo.scenes, out, one_cell, force=True, run_id="demo"))
    assert single.cells[0].run_id == _obj(cells[2])["run_id"]
    report = single.cells[0].report
    assert report.status == "complete"
    assert report.cache_hits == 1 and report.frames_run == 0
    assert report.completed == ("demo-junction",)
    run_id = str(_obj(cells[2])["run_id"])
    provenance = _obj(_obj(json.loads((out / run_id / "run.json").read_text(encoding="utf-8"))))
    assert _obj(provenance["provenance"])["cache_hits"] == 1
    assert _obj(provenance["provenance"])["frames_run"] == 0
    assert _obj(_obj(provenance["provenance"])["perturbation"]) == _obj(_obj(cells[2])["spec"])
    assert json.loads(before) == document


# --- determinism, multiple eval configs and the schema --------------------------------


def test_the_same_spec_and_seed_give_the_same_numbers(coop: Path, tmp_path: Path) -> None:
    definition = "pose_noise_xy: [0.0, 1.0]\nseeds: [0, 1]"
    first = run_sweep(_options(coop, tmp_path / "a", definition, cache=False))
    second = run_sweep(_options(coop, tmp_path / "b", definition, cache=False))
    assert len(first.cells) == 4
    assert [cell.run_id for cell in first.cells] == [cell.run_id for cell in second.cells]
    assert [cell.evaluations for cell in first.cells] == [cell.evaluations for cell in second.cells]
    # The output has no timestamp and no output path: independent runs write the same bytes.
    assert first.path.read_bytes() == second.path.read_bytes()


def test_every_eval_config_is_recorded_under_its_name(
    coop: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fine = tmp_path / "fine.yaml"
    fine.write_text(
        "criterion: iou_bev\nthresholds: [0.5]\ndisplay_threshold: 0.5\n", encoding="utf-8"
    )
    centre = tmp_path / "centre.yaml"
    centre.write_text(
        "criterion: centre\nthresholds: [2.0]\ndisplay_threshold: 2.0\n", encoding="utf-8"
    )
    out = tmp_path / "out"
    argv = [
        "robustness",
        "sweep",
        "pose_noise_xy: [0.0, 1.0]\nseeds: [0]",
        "--manifest",
        str(FAKE),
        "--scenes",
        str(coop),
        "--out",
        str(out),
        "--run-id",
        "eval",
        "--config",
        str(fine),
        "--config",
        f"by-centre={centre}",
    ]
    main(argv)
    printed = capsys.readouterr().out
    assert "cells 2 (2 perturbation combinations x 1 seed), eval 2" in printed
    document = _document(out)
    validate_schema(document, SCHEMA)
    choices = [_obj(item) for item in _arr(document["eval"])]
    assert [choice["name"] for choice in choices] == ["fine", "by-centre"]
    assert _obj(_obj(choices[0])["config"])["criterion"] == "iou_bev"
    assert _obj(_obj(choices[1])["config"])["criterion"] == "centre"
    cells = _arr(document["cells"])
    assert len(cells) == 2
    for item in cells:
        evaluations = _obj(_obj(item)["eval"])
        assert set(evaluations) == {"fine", "by-centre"}
        fine_eval = _obj(evaluations["fine"])
        assert fine_eval["criterion"] == "iou_bev"
        assert set(_obj(fine_eval["mAP"])) == {"mAP@0.5 all"}
        assert _obj(_obj(fine_eval["mAP_display"]))["field"] == "mAP@0.5 all"
        centre_eval = _obj(evaluations["by-centre"])
        assert centre_eval["criterion"] == "centre"
        assert set(_obj(centre_eval["mAP"])) == {"mAP@2.0 all"}

    # A repeated config name is refused before anything runs.
    with pytest.raises(SystemExit) as info:
        main(
            [
                "robustness",
                "sweep",
                "pose_noise_xy: [0]",
                "--manifest",
                str(FAKE),
                "--scenes",
                str(coop),
                "--out",
                str(tmp_path / "never"),
                "--config",
                f"same={fine}",
                "--config",
                f"same={centre}",
            ]
        )
    assert info.value.code == 1
    assert "names 'same' twice" in capsys.readouterr().err
    assert not (tmp_path / "never").exists()

    # The schema is stable: a mutated document is refused at the named path.
    with pytest.raises(SchemaError, match="format"):
        validate_schema({**document, "format": "something-else"}, SCHEMA)
    without_cells = dict(document)
    del without_cells["cells"]
    with pytest.raises(SchemaError, match="missing cells"):
        validate_schema(without_cells, SCHEMA)
    bad = cast(dict[str, object], json.loads(json.dumps(document)))
    bad_cell = cast(dict[str, object], cast(list[object], bad["cells"])[0])
    cast(dict[str, object], bad_cell["spec"])["packet_loss"] = 2
    with pytest.raises(SchemaError, match="packet_loss"):
        validate_schema(bad, SCHEMA)


def test_a_max_agents_axis_leaves_no_chart_slice(coop: Path, tmp_path: Path) -> None:
    # max_agents has no neutral 0, so no other axis has a 0 slice and max_agents itself is
    # not a chart axis: the complete grid stays in aggregates, charts stays empty.
    result = run_sweep(
        _options(coop, tmp_path / "out", "max_agents: [1, 2]\npose_noise_xy: [0, 1]")
    )
    assert len(result.cells) == 4
    assert len(result.aggregates) == 4
    assert _arr(result.document["charts"]) == []


# --- an evaluation preset for every cell (docs/robustness.md) -------------------------

# The top-level keys of sweep.json before `preset` existed, in order.
KEYS_WITHOUT_PRESET = [
    "format",
    "format_version",
    "model",
    "dataset",
    "eval",
    "grid",
    "cells",
    "aggregates",
    "charts",
]
PRESET_GRID = "pose_noise_xy: [0.0, 0.5]\nseeds: [0]"


def _cell_files(out: Path, cell: object) -> tuple[dict[str, object], dict[str, object] | None]:
    """One cell's scene ``metrics.json`` and its ``evaluation.json`` (``None`` without one)."""
    run_id = str(_obj(cell)["run_id"])
    metrics = _obj(json.loads((out / run_id / "coop" / "metrics.json").read_text("utf-8")))
    return metrics, read_record(out, run_id)


def test_a_sweep_under_an_evaluation_preset_records_it_once_and_in_every_cell(
    coop: Path, tmp_path: Path
) -> None:
    """coperceive-default-v1 locks the default config, so the sweep under it has the numbers
    of the plain sweep: sweep.json differs only by the preset and the name of its one eval
    entry, and each cell says what ``eval run --preset`` says."""
    plain_out, preset_out = tmp_path / "plain", tmp_path / "preset"
    preset = get_preset("coperceive-default-v1")
    run_sweep(_options(coop, plain_out, PRESET_GRID))
    result = run_sweep(_options(coop, preset_out, PRESET_GRID, evals=(preset_eval(preset.id),)))
    plain, document = _document(plain_out), _document(preset_out)

    # Without a preset: the document and the cells' files are what they were.
    assert list(plain) == KEYS_WITHOUT_PRESET
    validate_schema(plain, SCHEMA)
    for cell in _arr(plain["cells"]):
        metrics, record = _cell_files(plain_out, cell)
        assert "preset" not in metrics and record is None

    # With one: recorded once, after `eval`; nothing else moves.
    assert list(document) == [*KEYS_WITHOUT_PRESET[:5], "preset", *KEYS_WITHOUT_PRESET[5:]]
    assert document["preset"] == preset.reference
    validate_schema(document, SCHEMA)
    (choice,) = _arr(document["eval"])
    assert _obj(choice)["name"] == preset.id and _obj(choice)["path"] is None
    renamed = json.dumps({key: document[key] for key in KEYS_WITHOUT_PRESET})
    assert renamed.replace(f'"{preset.id}"', '"default"') == json.dumps(plain)
    assert len(_arr(document["cells"])) == 2
    for cell in _arr(document["cells"]):
        metrics, record = _cell_files(preset_out, cell)
        assert metrics["preset"] == preset.reference
        assert record is not None and record["preset"] == preset.reference
        assert record["command"] == "robustness sweep" and record["status"] == "ok"
        assert record["preset_requirements"] == []
    assert all(cell.requirements == () for cell in result.cells)
    with pytest.raises(SchemaError):
        validate_schema({**document, "preset": {"id": preset.id}}, SCHEMA)


def test_a_sweep_without_a_preset_leaves_no_record_of_an_earlier_preset_sweep(
    coop: Path, tmp_path: Path
) -> None:
    """Cell run ids do not depend on the eval choice, so a second sweep in the same folder
    scores the same run directories again. Without --preset it writes no evaluation.json,
    and the one the preset sweep wrote must not stay behind to name a preset, a config hash
    and requirement results for metrics that were scored under another config."""
    out, fresh = tmp_path / "out", tmp_path / "fresh"
    preset = get_preset("opencood-style-v1")
    run_sweep(_options(coop, out, PRESET_GRID, evals=(preset_eval(preset.id),)))
    cells = _arr(_document(out)["cells"])
    assert len(cells) == 2
    for cell in cells:
        metrics, record = _cell_files(out, cell)
        assert metrics["preset"] == preset.reference
        assert record is not None and record["preset"] == preset.reference

    run_sweep(_options(coop, out, PRESET_GRID))
    run_sweep(_options(coop, fresh, PRESET_GRID))
    # The same run directories, scored again under the default config: what a sweep in a
    # new folder writes, and nothing of the preset.
    assert (out / "sweep.json").read_bytes() == (fresh / "sweep.json").read_bytes()
    again = _arr(_document(out)["cells"])
    assert [_obj(cell)["run_id"] for cell in again] == [_obj(cell)["run_id"] for cell in cells]
    for cell in again:
        metrics, record = _cell_files(out, cell)
        assert "preset" not in metrics and record is None
        fresh_metrics, _none = _cell_files(fresh, cell)
        assert metrics["config"] == fresh_metrics["config"]
        assert _obj(metrics["config"])["thresholds"] != list(preset.config.thresholds)
        assert not (out / str(_obj(cell)["run_id"]) / "evaluation.json").exists()

    # A record that `eval run` wrote for a cell goes the same way when the sweep scores the
    # cell again: the sweep's metrics are not that record's.
    run_id = str(_obj(again[0])["run_id"])
    main(["eval", "run", run_id, "--root", str(coop), "--predictions", str(out)])
    assert read_record(out, run_id) is not None
    run_sweep(_options(coop, out, PRESET_GRID))
    assert read_record(out, run_id) is None


def test_a_cell_that_cannot_be_scored_keeps_its_earlier_scores(
    coop: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "out"
    preset = get_preset("opencood-style-v1")
    run_sweep(_options(coop, out, PRESET_GRID, evals=(preset_eval(preset.id),)))
    first = _arr(_document(out)["cells"])[0]
    before = _cell_files(out, first)
    assert before[1] is not None

    def fails(*_args: object, **_kwargs: object) -> SceneEvaluation:
        raise EvaluationError("synthetic failure")

    monkeypatch.setattr(evaluate, "evaluate_scene", fails)
    with pytest.raises(SweepError, match="synthetic failure"):
        run_sweep(_options(coop, out, PRESET_GRID))
    assert _cell_files(out, first) == before


def test_a_sweep_run_again_under_another_preset_names_only_the_new_one(
    coop: Path, tmp_path: Path
) -> None:
    """The other two reruns in one folder. Under another preset the same run directories
    are scored again, and their files and sweep.json name the new preset alone; under the
    same preset once more nothing moves. Both leave what a sweep in a new folder writes."""
    out, fresh = tmp_path / "out", tmp_path / "fresh"
    first, second = get_preset("opencood-style-v1"), get_preset("coperceive-default-v1")
    run_sweep(_options(coop, out, PRESET_GRID, evals=(preset_eval(first.id),)))
    run_ids = [_obj(cell)["run_id"] for cell in _arr(_document(out)["cells"])]
    assert len(run_ids) == 2
    run_sweep(_options(coop, fresh, PRESET_GRID, evals=(preset_eval(second.id),)))
    for _rerun in ("another preset", "the same preset"):
        run_sweep(_options(coop, out, PRESET_GRID, evals=(preset_eval(second.id),)))
        assert (out / "sweep.json").read_bytes() == (fresh / "sweep.json").read_bytes()
        document = _document(out)
        assert document["preset"] == second.reference
        assert first.id not in (out / "sweep.json").read_text(encoding="utf-8")
        assert [_obj(cell)["run_id"] for cell in _arr(document["cells"])] == run_ids
        for cell in _arr(document["cells"]):
            metrics, record = _cell_files(out, cell)
            assert metrics["preset"] == second.reference
            assert _obj(metrics["config"])["thresholds"] == list(second.config.thresholds)
            assert record is not None and record["preset"] == second.reference
            assert record["config_sha256"] == config_sha256(second.config)
            # opencood-style-v1 declares requirements; coperceive-default-v1 declares none.
            assert record["preset_requirements"] == []


def test_cli_sweep_preset_is_checked_before_any_run_and_reports_contradictions(
    coop: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "out"
    config = tmp_path / "eval.yaml"
    config.write_text("thresholds: [0.5]\n", encoding="utf-8")
    argv = [
        "robustness",
        "sweep",
        PRESET_GRID,
        "--manifest",
        str(SWEEP_MANIFEST),
        "--scenes",
        str(coop),
        "--out",
        str(out),
    ]
    together = "--preset and --config cannot be used together"
    refusals = (
        (["--preset", "nope-v1"], "unknown evaluation preset 'nope-v1'", "eval presets list"),
        (["--preset", "coperceive-default-v1", "--config", str(config)], together, "Drop --config"),
    )
    for flags, what, remedy in refusals:
        with pytest.raises(SystemExit) as info:
            main([*argv, *flags])
        assert info.value.code == 1
        error = capsys.readouterr().err
        assert what in error and remedy in error and error.count("\n") == 1
        assert not out.exists()  # nothing ran

    # opencood-style-v1 declares the class vehicle and noise none: this plugin lists other
    # classes (both cells), and the second cell is perturbed.
    preset = get_preset("opencood-style-v1")
    main([*argv, "--preset", preset.id])
    printed = capsys.readouterr().out.splitlines()
    assert f"evaluation preset: {preset.id} (sha256 {preset.sha256})" in printed
    (warning,) = [line for line in printed if line.startswith("warning:")]
    assert f"2 of 2 cells contradict what evaluation preset '{preset.id}' declares" in warning
    assert "(classes, noise)" in warning and "evaluation.json lists the result" in warning
    document = _document(out)
    assert document["preset"] == preset.reference
    validate_schema(document, SCHEMA)
    noise: list[object] = []
    for cell in _arr(document["cells"]):
        _metrics, record = _cell_files(out, cell)
        assert record is not None
        results = {
            str(_obj(item)["requirement"]): _obj(item)["result"]
            for item in _arr(record["preset_requirements"])
        }
        assert results["classes"] == "contradicts" and results["split"] == "not reported"
        noise.append(results["noise"])
    # The baseline cell (pose_noise_xy 0) turns nothing on; the other cell is perturbed.
    assert noise == ["not reported", "contradicts"]


def test_slurm_jobs_are_the_same_with_and_without_an_evaluation_preset(
    coop: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The sweep scores when it is run again without --slurm, so --preset changes no job:
    with --slurm the id is only checked."""
    out = tmp_path / "out"
    argv = [
        "robustness",
        "sweep",
        PRESET_GRID,
        "--manifest",
        str(FAKE),
        "--scenes",
        str(coop),
        "--out",
        str(out),
        "--run-id",
        "job",
        "--slurm",
        "--slurm-partition",
        "test-partition",
        "--slurm-scratch-template",
        "/scratch/$USER/$SLURM_JOB_ID",
        "--slurm-python",
        "/opt/venv/bin/python",
        "--slurm-logs",
        str(tmp_path / "logs"),
        "--slurm-results",
        str(tmp_path / "results"),
    ]

    def scripts() -> list[str]:
        paths = sorted((out / ".slurm").glob("job-*.sbatch"))
        return [path.read_text(encoding="utf-8") for path in paths]

    main(argv)
    plain = scripts()
    assert len(plain) == 2
    main([*argv, "--preset", "coperceive-default-v1"])
    assert scripts() == plain
    assert not any("preset" in text for text in plain)
    assert not (out / "sweep.json").exists()
    capsys.readouterr()
    with pytest.raises(SystemExit) as info:
        main([*argv, "--preset", "nope-v1"])
    assert info.value.code == 1
    assert "unknown evaluation preset 'nope-v1'" in capsys.readouterr().err


# --- Slurm ----------------------------------------------------------------------------


def test_slurm_emits_one_sbatch_per_cell(
    coop: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "out"
    logs = tmp_path / "logs"
    results = tmp_path / "results"
    argv = [
        "robustness",
        "sweep",
        "pose_noise_xy: [0.0, 1.0]\nseeds: [0]",
        "--manifest",
        str(FAKE),
        "--scenes",
        str(coop),
        "--out",
        str(out),
        "--run-id",
        "job",
        "--slurm",
        "--slurm-partition",
        "test-partition",
        "--slurm-scratch-template",
        "/scratch/$USER/$SLURM_JOB_ID",
        "--slurm-python",
        "/opt/venv/bin/python",
        "--slurm-logs",
        str(logs),
        "--slurm-results",
        str(results),
    ]
    main(argv)
    printed = capsys.readouterr().out
    assert printed.count("wrote ") == 2
    assert "no job submitted" in printed
    assert not (out / "sweep.json").exists()  # a sweep is written when it is evaluated

    slurm = out / ".slurm"
    scripts = sorted(slurm.glob("job-*.sbatch"))
    assert len(scripts) == 2
    assert len(list(slurm.glob("job-*.scenes.txt"))) == 2
    texts = [path.read_text(encoding="utf-8") for path in scripts]
    script = texts[0]
    assert "#SBATCH --partition=test-partition" in script
    assert "#SBATCH --array" not in script  # one sbatch per cell, not an array job
    assert 'SCRATCH="/scratch/$USER/$SLURM_JOB_ID"' in script
    assert "rsync -a --files-from=" in script
    assert '"$SCRATCH/scenes"' in script
    assert "--perturb" in script
    assert "pose_noise_xy=" in script
    assert "seed=0" in script
    assert f"mkdir -p {out.resolve()}/job-" in script  # the run is copied home
    assert 'exit "$RC"' in script
    assert not any(line.startswith("sbatch ") for line in script.splitlines())

    # Emission is deterministic: the same command writes the same bytes.
    main(argv)
    capsys.readouterr()
    assert [path.read_text(encoding="utf-8") for path in scripts] == texts


def test_submit_is_refused_without_the_job_array_form(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``--submit`` belongs to the job array form (tests/test_sweep_array.py). Without that
    form the sweep still submits nothing: the flag is refused before any work, alone and
    with the per-cell ``--slurm``."""
    argv = [
        "robustness",
        "sweep",
        "pose_noise_xy: [0]",
        "--manifest",
        str(FAKE),
        "--scenes",
        str(tmp_path),
        "--out",
        str(tmp_path / "out"),
        "--submit",
    ]
    for extra in ([], ["--slurm"]):
        with pytest.raises(SystemExit) as info:
            main([*argv, *extra])
        assert info.value.code == 1
        error = capsys.readouterr().err
        assert "--submit needs --slurm and --slurm-array" in error
        assert "submits nothing" in error
        assert not (tmp_path / "out").exists()
