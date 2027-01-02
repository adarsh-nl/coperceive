# SPDX-License-Identifier: Apache-2.0
"""``coperceive predictions import`` and ``coperceive eval run|report|compare`` through
``coperceive.cli.main`` (``docs/spec/predictions.md`` §Import, §``metrics.json``) on the
cooperative fixture with the synthetic predictions of ``tests/eval_fixture.py``.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
from coperceive.cli import main
from coperceive.evaluation.config import DEFAULT_CONFIG
from coperceive.evaluation.evaluate import evaluate_run
from coperceive.evaluation.predictions import PredictionBox, read_run_meta, write_run
from coperceive.evaluation.scoring import read_record
from coperceive.store import write_scene

from tests.budget_fixture import scene as budget_scene
from tests.cooperative import cooperative_scene
from tests.eval_fixture import get_record, set_record, synthetic_predictions

SCENE_ID = "coop"


def _jsonl_row(box: PredictionBox, *, with_scene: bool) -> dict[str, object]:
    rotation = box.box_from_rpy
    row: dict[str, object] = {
        "agent_id": box.agent_id,
        "source": box.source,
        "time_us": box.time_us,
        "category": box.category,
        "score": box.score,
        "track_id": box.track_id,
        "cx": box.center[0],
        "cy": box.center[1],
        "cz": box.center[2],
        "length": box.size_lwh[0],
        "width": box.size_lwh[1],
        "height": box.size_lwh[2],
        "qw": rotation.qw,
        "qx": rotation.qx,
        "qy": rotation.qy,
        "qz": rotation.qz,
        "frame": box.frame.value,
    }
    if with_scene:
        row["scene_id"] = SCENE_ID
    return row


def _prepare(tmp_path: Path, *, with_scene: bool = True) -> tuple[Path, Path]:
    """Write the fixture scene to ``<tmp>/scenes/coop`` and the predictions to a JSONL file."""
    scene = replace(cooperative_scene(), scene_id=SCENE_ID)
    root = tmp_path / "scenes"
    write_scene(scene, root / SCENE_ID)
    _, boxes = synthetic_predictions(scene)
    jsonl = tmp_path / "boxes.jsonl"
    jsonl.write_text(
        "".join(json.dumps(_jsonl_row(box, with_scene=with_scene)) + "\n" for box in boxes),
        encoding="utf-8",
    )
    return root, jsonl


def _import(root: Path, jsonl: Path, *extra: str) -> None:
    main(
        [
            "predictions",
            "import",
            str(jsonl),
            "--run",
            "synthetic",
            "--root",
            str(root),
            "--score-note",
            "constant",
            *extra,
        ]
    )


def test_import_writes_boxes_and_run_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root, jsonl = _prepare(tmp_path)
    _import(root, jsonl)
    run_dir = root / "predictions" / "synthetic"
    assert (run_dir / SCENE_ID / "boxes.parquet").is_file()
    assert (run_dir / "run.json").is_file()
    meta = read_run_meta(root / "predictions", "synthetic")
    assert meta.score_note == "constant"
    assert set(meta.source_names) == {"single", "fused"}
    assert dict(meta.sources)["single"] == "imported"
    assert "car" in meta.categories and "truck" in meta.categories
    out = capsys.readouterr().out
    assert "wrote" in out and "scenes 1" in out


def test_import_takes_scene_from_flag_and_source_notes(tmp_path: Path) -> None:
    root, jsonl = _prepare(tmp_path, with_scene=False)
    _import(
        root,
        jsonl,
        "--scene",
        SCENE_ID,
        "--model",
        "fixture",
        "--categories",
        "car,truck,pedestrian",
        "--source-note",
        "single=own sensors",
    )
    meta = read_run_meta(root / "predictions", "synthetic")
    assert meta.model == "fixture"
    assert meta.categories == ("car", "truck", "pedestrian")
    assert dict(meta.sources) == {"single": "own sensors", "fused": "imported"}


def _import_nothing(tmp_path: Path, agents: tuple[str, ...], *extra: str) -> Path:
    """Import a file without a row for scene ``two``, which has ``agents`` and one car."""
    root = tmp_path / "scenes"
    write_scene(budget_scene("two", poses={agent: (0,) for agent in agents}), root / "two")
    jsonl = tmp_path / "boxes.jsonl"
    jsonl.write_text("", encoding="utf-8")
    _import(root, jsonl, "--scene", "two", "--categories", "car", *extra)
    return root


def test_import_of_an_empty_scene_records_the_output_it_is_certain_of(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """One agent and a named source: the car there is missed. Before, nothing said whose
    output was empty, and the scene was evaluated with none."""
    root = _import_nothing(tmp_path, ("ego",), "--source-note", "single=own sensors")
    out = capsys.readouterr().out
    assert "no box in scene two: recorded as an empty result of ego/single" in out
    assert get_record(root / "predictions", "synthetic", "two") == {"outputs": [["ego", "single"]]}
    main(["eval", "run", "synthetic", "--root", str(root)])
    path = root / "predictions" / "synthetic" / "two" / "metrics.json"
    (output,) = json.loads(path.read_text(encoding="utf-8"))["outputs"]
    assert (output["agent_id"], output["source"]) == ("ego", "single")
    assert (output["totals"]["gt"], output["totals"]["miss"]) == (1, 1)


@pytest.mark.parametrize(
    ("agents", "extra"),
    [(("ego", "car-b"), ("--source-note", "single=own sensors")), (("ego",), ())],
    ids=["two-agents", "no-source"],
)
def test_import_of_an_empty_scene_guesses_no_output(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    agents: tuple[str, ...],
    extra: tuple[str, ...],
) -> None:
    root = _import_nothing(tmp_path, agents, *extra)
    assert "note: the file has no box for scene two" in capsys.readouterr().err
    assert get_record(root / "predictions", "synthetic", "two") is None
    with pytest.raises(SystemExit) as caught:
        main(["eval", "run", "synthetic", "--root", str(root)])
    assert caught.value.code == 1
    out = capsys.readouterr().out
    assert "error\ttwo: the run does not record whose output this scene lacks" in out


def test_import_without_scene_column_needs_the_flag(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root, jsonl = _prepare(tmp_path, with_scene=False)
    with pytest.raises(SystemExit) as caught:
        _import(root, jsonl)
    assert caught.value.code == 1
    assert "--scene" in capsys.readouterr().err


def test_import_refuses_to_overwrite_without_force(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root, jsonl = _prepare(tmp_path)
    _import(root, jsonl)
    with pytest.raises(SystemExit) as caught:
        _import(root, jsonl)
    assert caught.value.code == 1
    assert "force" in capsys.readouterr().err
    _import(root, jsonl, "--force")


def test_import_rejects_a_row_of_an_unknown_agent(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root, jsonl = _prepare(tmp_path)
    scene = replace(cooperative_scene(), scene_id=SCENE_ID)
    _, boxes = synthetic_predictions(scene)
    rows = [_jsonl_row(box, with_scene=True) for box in boxes]
    rows[3]["agent_id"] = "ghost"
    jsonl.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    with pytest.raises(SystemExit) as caught:
        _import(root, jsonl)
    assert caught.value.code == 1
    err = capsys.readouterr().err
    assert "row 3" in err and "ghost" in err
    assert not (root / "predictions").exists()


def test_import_without_score_note_exits_2(tmp_path: Path) -> None:
    root, jsonl = _prepare(tmp_path)
    with pytest.raises(SystemExit) as caught:
        main(["predictions", "import", str(jsonl), "--run", "synthetic", "--root", str(root)])
    assert caught.value.code == 2


def test_eval_run_uses_the_protocol_recorded_in_run_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A run made for a protocol is scored under it unless --protocol or a config file
    says otherwise; the choice is therefore recorded with the run, not hidden globally."""
    root, jsonl = _prepare(tmp_path)
    _import(root, jsonl)
    run_json = root / "predictions" / "synthetic" / "run.json"
    document = json.loads(run_json.read_text(encoding="utf-8"))
    document["provenance"] = {"eval_protocol": "legacy"}
    run_json.write_text(json.dumps(document), encoding="utf-8")

    main(["eval", "run", "synthetic", "--root", str(root)])
    capsys.readouterr()
    metrics = json.loads(
        (root / "predictions" / "synthetic" / SCENE_ID / "metrics.json").read_text(encoding="utf-8")
    )
    assert metrics["config"]["ranking_scope"] == "pooled"
    assert metrics["config"]["gt_scope"] == "ego_only"

    # An explicit choice wins over the recorded one.
    main(["eval", "run", "synthetic", "--root", str(root), "--protocol", "default"])
    capsys.readouterr()
    metrics = json.loads(
        (root / "predictions" / "synthetic" / SCENE_ID / "metrics.json").read_text(encoding="utf-8")
    )
    assert metrics["config"]["ranking_scope"] == "per_frame"
    assert metrics["config"]["gt_scope"] == "connected_union"


def test_eval_run_report_and_compare(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root, jsonl = _prepare(tmp_path)
    # The fixture's run.json list: the cone in the ground truth is not on it.
    _import(root, jsonl, "--categories", "car,truck,pedestrian,sign,pole")
    capsys.readouterr()

    main(["eval", "run", "synthetic", "--root", str(root)])
    out = capsys.readouterr().out
    assert out.splitlines() == [
        "evaluated 1 skipped 0 errors 0",
        f"warning\t{SCENE_ID}: category 'cone' is not in run.json categories",
    ]
    scene_out = root / "predictions" / "synthetic" / SCENE_ID
    assert (scene_out / "matches.parquet").is_file()
    assert (scene_out / "metrics.json").is_file()
    metrics = json.loads((scene_out / "metrics.json").read_text(encoding="utf-8"))
    assert metrics["created_utc"].endswith("Z") and len(metrics["created_utc"]) == 20

    main(["eval", "report", "synthetic", "--root", str(root)])
    out = capsys.readouterr().out
    assert "| scene |" in out and "AP@0.5" in out
    assert f"| {SCENE_ID} | vehicle | single |" in out
    assert "| all |" in out

    main(["eval", "compare", "synthetic", "synthetic", "--root", str(root)])
    out = capsys.readouterr().out
    assert f"| {SCENE_ID} | vehicle | single |" in out
    assert "+0.000" in out


def test_compare_says_when_two_runs_were_evaluated_with_different_configs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A delta between two runs is a model difference only if the rules were the same.

    The same boxes under two run ids, one evaluated with the defaults and one within
    50 m at score 0.4: the table used to print its deltas with nothing to say that
    they came from the config. It now names the keys that differ, with both values.
    """
    root, jsonl = _prepare(tmp_path)
    _import(root, jsonl)
    main(
        [
            "predictions",
            "import",
            str(jsonl),
            "--run",
            "second",
            "--root",
            str(root),
            "--score-note",
            "constant",
        ]
    )
    config = tmp_path / "eval.yaml"
    config.write_text("max_range_m: 50\nscore_threshold: 0.4\n", encoding="utf-8")
    main(["eval", "run", "synthetic", "--root", str(root)])
    main(["eval", "run", "second", "--root", str(root), "--config", str(config)])
    capsys.readouterr()

    main(["eval", "compare", "synthetic", "second", "--root", str(root)])
    out = capsys.readouterr().out
    note = next(line for line in out.splitlines() if line.startswith("note:"))
    assert "'synthetic'" in note and "'second'" in note and "different configs" in note
    assert "max_range_m: null vs 50.0" in note
    assert "score_threshold: 0.3 vs 0.4" in note
    assert "criterion" not in note
    assert "| scene |" in out

    # Two runs under one config compare without a note.
    main(["eval", "compare", "synthetic", "synthetic", "--root", str(root)])
    assert "note:" not in capsys.readouterr().out


def test_compare_refuses_runs_scored_under_different_protocols(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """docs/eval-spec.md A.2, A.12: ranking_scope, gt_scope and comm_range_m are the
    protocol. AP under another protocol is another quantity, so eval compare refuses
    it, including a different communication range, which it used to pass with a note.
    """
    import json

    root, jsonl = _prepare(tmp_path)
    _import(root, jsonl)
    main(
        [
            "predictions",
            "import",
            str(jsonl),
            "--run",
            "second",
            "--root",
            str(root),
            "--score-note",
            "constant",
        ]
    )
    main(["eval", "run", "synthetic", "--root", str(root)])

    def second_with(config_text: str) -> None:
        config = tmp_path / "eval.yaml"
        config.write_text(config_text, encoding="utf-8")
        main(["eval", "run", "second", "--root", str(root), "--config", str(config)])
        capsys.readouterr()

    def refused() -> str:
        with pytest.raises(SystemExit) as caught:
            main(["eval", "compare", "synthetic", "second", "--root", str(root)])
        assert caught.value.code == 1
        return capsys.readouterr().err

    second_with("ranking_scope: pooled\n")
    assert "different protocols" in refused()
    second_with("comm_range_m: 50\n")
    err = refused()
    assert "connected_union (70 m)" in err and "connected_union (50 m)" in err
    # A run evaluated before the protocol keys is legacy and is not set beside a current one.
    second_with("")
    for metrics in (root / "predictions" / "second").glob("*/metrics.json"):
        document = json.loads(metrics.read_text(encoding="utf-8"))
        for key in ("ranking_scope", "gt_scope", "comm_range_m"):
            document["config"].pop(key)
        metrics.write_text(json.dumps(document), encoding="utf-8")
    assert "legacy (pooled, ego-only)" in refused()


def test_eval_run_with_explicit_predictions_root_config_and_scenes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root, jsonl = _prepare(tmp_path)
    predictions = tmp_path / "elsewhere"
    _import(root, jsonl, "--predictions", str(predictions))
    assert (predictions / "synthetic" / SCENE_ID / "boxes.parquet").is_file()
    config = tmp_path / "eval.yaml"
    config.write_text("criterion: centre\nthresholds: [2.0, 1.0]\ndisplay_threshold: 2.0\n")
    capsys.readouterr()
    main(
        [
            "eval",
            "run",
            "synthetic",
            "--root",
            str(root),
            "--predictions",
            str(predictions),
            "--config",
            str(config),
            "--scenes",
            SCENE_ID,
        ]
    )
    assert capsys.readouterr().out.splitlines()[0] == "evaluated 1 skipped 0 errors 0"
    metrics = json.loads(
        (predictions / "synthetic" / SCENE_ID / "metrics.json").read_text(encoding="utf-8")
    )
    assert metrics["config"]["criterion"] == "centre"
    main(["eval", "report", "synthetic", "--root", str(root), "--predictions", str(predictions)])
    assert "AP@2.0" in capsys.readouterr().out


def test_eval_run_reports_a_scene_error_and_exits_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root, jsonl = _prepare(tmp_path)
    _import(root, jsonl)
    capsys.readouterr()
    with pytest.raises(SystemExit) as caught:
        main(["eval", "run", "synthetic", "--root", str(root), "--scenes", f"{SCENE_ID},nope"])
    assert caught.value.code == 1
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "evaluated 1 skipped 0 errors 1"
    assert lines[1].startswith("error\tnope: ")


def test_report_and_compare_name_the_scenes_the_last_scoring_failed_on(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``two`` has the metrics.json of an earlier scoring, with no output. Now it is an error,
    and without the note both commands read that file as if the scene were scored."""
    root, _ = _prepare(tmp_path)
    write_scene(budget_scene("two", poses={"ego": (0,)}), root / "two")
    meta, rows = synthetic_predictions(replace(cooperative_scene(), scene_id=SCENE_ID))
    predictions = root / "predictions"
    for run_id in ("synthetic", "other"):
        write_run(predictions, run_id, replace(meta, run_id=run_id), rows, outputs={"two": ()})
        main(["eval", "run", run_id, "--root", str(root)])
    set_record(predictions, "synthetic", "two", {})
    with pytest.raises(SystemExit) as caught:
        main(["eval", "run", "synthetic", "--root", str(root)])
    assert caught.value.code == 1
    earlier = predictions / "synthetic" / "two" / "metrics.json"
    assert json.loads(earlier.read_text(encoding="utf-8"))["outputs"] == []
    capsys.readouterr()
    note = "note: the last scoring of synthetic reported an error for two."
    main(["eval", "report", "synthetic", "--root", str(root)])
    assert note in capsys.readouterr().out
    main(["eval", "compare", "synthetic", "other", "--root", str(root)])
    out = capsys.readouterr().out
    assert note in out and "the last scoring of other" not in out


def test_eval_run_unknown_run_exits_1(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root, jsonl = _prepare(tmp_path)
    _import(root, jsonl)
    capsys.readouterr()
    with pytest.raises(SystemExit) as caught:
        main(["eval", "run", "nope", "--root", str(root)])
    assert caught.value.code == 1
    assert "nope" in capsys.readouterr().err


def test_eval_run_without_predictions_root_exits_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root, _ = _prepare(tmp_path)
    with pytest.raises(SystemExit) as caught:
        main(["eval", "run", "synthetic", "--root", str(root)])
    assert caught.value.code == 1
    assert "--predictions" in capsys.readouterr().err


def test_eval_run_missing_config_file_exits_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root, jsonl = _prepare(tmp_path)
    _import(root, jsonl)
    capsys.readouterr()
    with pytest.raises(SystemExit) as caught:
        main(
            [
                "eval",
                "run",
                "synthetic",
                "--root",
                str(root),
                "--config",
                str(tmp_path / "absent.yaml"),
            ]
        )
    assert caught.value.code == 1
    assert "absent.yaml" in capsys.readouterr().err


def test_eval_report_of_an_unevaluated_run_exits_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root, jsonl = _prepare(tmp_path)
    _import(root, jsonl)
    capsys.readouterr()
    with pytest.raises(SystemExit) as caught:
        main(["eval", "report", "synthetic", "--root", str(root)])
    assert caught.value.code == 1
    assert "eval run" in capsys.readouterr().err


def test_import_refuses_a_scene_flag_that_breaks_the_scene_id_rule(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root, jsonl = _prepare(tmp_path, with_scene=False)
    outside = tmp_path / "x"
    outside.mkdir()
    (outside / "manifest.json").write_text("{}", encoding="utf-8")  # must never be opened
    with pytest.raises(SystemExit) as caught:
        _import(root, jsonl, "--scene", "../x")
    assert caught.value.code == 1
    err = capsys.readouterr().err
    assert err.count("\n") == 1 and "../x" in err
    assert not (root / "predictions").exists()


def test_import_refuses_a_scene_id_column_that_breaks_the_scene_id_rule(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root, jsonl = _prepare(tmp_path)
    outside = tmp_path / "x"
    outside.mkdir()
    (outside / "manifest.json").write_text("{}", encoding="utf-8")  # must never be opened
    scene = replace(cooperative_scene(), scene_id=SCENE_ID)
    _, boxes = synthetic_predictions(scene)
    rows = [_jsonl_row(box, with_scene=True) for box in boxes]
    rows[2]["scene_id"] = "../x"
    jsonl.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    with pytest.raises(SystemExit) as caught:
        _import(root, jsonl)
    assert caught.value.code == 1
    err = capsys.readouterr().err
    assert err.count("\n") == 1 and "row 2" in err and "../x" in err
    assert not (root / "predictions").exists()


def test_import_reports_a_malformed_scene_manifest_in_one_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root, jsonl = _prepare(tmp_path)
    (root / SCENE_ID / "manifest.json").write_text("{}", encoding="utf-8")
    with pytest.raises(SystemExit) as caught:
        _import(root, jsonl)
    assert caught.value.code == 1
    err = capsys.readouterr().err
    assert err.count("\n") == 1 and "row 0" in err and SCENE_ID in err
    assert not (root / "predictions").exists()


# --- evaluation presets (docs/adr/0025-evaluation-presets.md) ---------------------------------

DEFAULT_PRESET = "coperceive-default-v1"
GRIFFIN_PRESET = "griffin-25m-acceptance-iou-v1"


def _shown(capsys: pytest.CaptureFixture[str], preset_id: str) -> dict[str, Any]:
    """One evaluation preset as ``eval presets show --json`` prints it."""
    capsys.readouterr()
    main(["eval", "presets", "show", preset_id, "--json"])
    return cast(dict[str, Any], json.loads(capsys.readouterr().out))


def _two_runs(tmp_path: Path) -> Path:
    """The same boxes imported under the run ids ``synthetic`` and ``second``."""
    root, jsonl = _prepare(tmp_path)
    _import(root, jsonl)
    main(
        [
            "predictions",
            "import",
            str(jsonl),
            "--run",
            "second",
            "--root",
            str(root),
            "--score-note",
            "constant",
        ]
    )
    return root


def _scene_metrics(root: Path, run_id: str) -> dict[str, Any]:
    path = root / "predictions" / run_id / SCENE_ID / "metrics.json"
    return cast(dict[str, Any], json.loads(path.read_text(encoding="utf-8")))


def _evaluation(root: Path, run_id: str) -> dict[str, Any]:
    path = root / "predictions" / run_id / "evaluation.json"
    return cast(dict[str, Any], json.loads(path.read_text(encoding="utf-8")))


def _rules_and_numbers(metrics: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in metrics.items() if k not in {"run_id", "created_utc", "preset"}}


def test_eval_presets_list_prints_every_built_in_evaluation_preset(
    capsys: pytest.CaptureFixture[str],
) -> None:
    main(["eval", "presets", "list"])
    out = capsys.readouterr().out
    assert "built-in evaluation presets" in out and "eval presets show <id>" in out
    main(["eval", "presets", "list", "--json"])
    document = json.loads(capsys.readouterr().out)
    assert document["format"] == "coperceive-eval-preset-list"
    assert document["format_version"] == 1
    ids = [preset["id"] for preset in document["presets"]]
    assert len(ids) == len(set(ids)) == 7
    assert {DEFAULT_PRESET, "coperceive-legacy-v1", GRIFFIN_PRESET, "opencood-style-v1"} <= set(ids)
    for preset in document["presets"]:
        assert re.fullmatch("[0-9a-f]{64}", preset["sha256"])
        line = next(line for line in out.splitlines() if line.startswith(preset["id"] + " "))
        assert preset["sha256"][:12] in line and preset["title"] in line
        assert preset == _shown(capsys, preset["id"])


def test_eval_presets_show_prints_every_value_with_its_source(
    capsys: pytest.CaptureFixture[str],
) -> None:
    document = _shown(capsys, "opencood-style-v1")
    main(["eval", "presets", "show", "opencood-style-v1"])
    out = capsys.readouterr().out
    assert out.startswith("evaluation preset: opencood-style-v1\n")
    assert f"sha256: {document['sha256']} " in out
    assert f"config sha256: {document['config_sha256']} " in out
    assert len(document["config"]) == 11
    for name in ("config", "requirements"):
        for key, value in document[name].items():
            assert f"  {key}: {json.dumps(value)}\n" in out
            if name == "requirements" and value is None:
                assert key not in document["sources"][name]
                continue
            source = document["sources"][name][key]
            assert source["source"] or source["unverified"], key
            for label, text in source.items():
                assert text is None or f"      {label}: {text}\n" in out
    assert "      unverified: " in out and "      not declared\n" in out
    assert document["approximates"] and f"approximates: {document['approximates']}\n" in out
    assert document["deviations"]
    for deviation in document["deviations"]:
        assert f"  - {deviation}\n" in out
    assert document["requirements"]["classes"] == ["vehicle"]
    assert document["config"]["thresholds"] == [0.3, 0.5, 0.7]
    canonical = json.dumps(document["config"], sort_keys=True, separators=(",", ":"))
    assert document["config_sha256"] == hashlib.sha256(canonical.encode()).hexdigest()


def test_eval_presets_show_of_an_unknown_id_says_how_to_list_them(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as caught:
        main(["eval", "presets", "show", "nope-v1"])
    assert caught.value.code == 1
    err = capsys.readouterr().err
    assert "unknown evaluation preset 'nope-v1'" in err
    assert DEFAULT_PRESET in err and "eval presets list" in err and err.count("\n") == 1


def test_eval_run_with_a_preset_records_it_beside_the_config(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """--preset scores exactly as the equivalent --config does and adds one sibling object:
    the config, its hash and every number are the same; only `preset` says where they came
    from. A hand-written config that equals a preset's is not attributed to it."""
    root = _two_runs(tmp_path)
    preset = _shown(capsys, GRIFFIN_PRESET)
    reference = {"id": GRIFFIN_PRESET, "sha256": preset["sha256"]}
    by_hand_config = tmp_path / "eval.yaml"
    by_hand_config.write_text(json.dumps(preset["config"]), encoding="utf-8")  # JSON is YAML

    main(["eval", "run", "synthetic", "--root", str(root), "--preset", GRIFFIN_PRESET])
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "evaluated 1 skipped 0 errors 0"
    assert f"evaluation preset: {GRIFFIN_PRESET} (sha256 {preset['sha256']})" in lines
    # Each declared requirement is reported with what run.json records about it; the earlier
    # note that they were declared and not checked is gone.
    assert not any(line.startswith("note: ") for line in lines)
    dataset = "run.json has no field that names the dataset"
    assert f"requirement dataset griffin-25m: not reported ({dataset})" in lines
    assert sum(line.startswith("requirement ") for line in lines) == 5
    main(["eval", "run", "second", "--root", str(root), "--config", str(by_hand_config)])
    by_hand_out = capsys.readouterr().out
    assert "evaluation preset" not in by_hand_out and "requirement " not in by_hand_out

    with_preset, by_hand = _scene_metrics(root, "synthetic"), _scene_metrics(root, "second")
    assert with_preset["preset"] == reference
    assert "preset" in by_hand and by_hand["preset"] is None
    assert with_preset["config"] == by_hand["config"] == preset["config"]
    assert "preset" not in with_preset["config"]
    assert _rules_and_numbers(with_preset) == _rules_and_numbers(by_hand)
    assert with_preset["format_version"] == 1

    record, by_hand_record = _evaluation(root, "synthetic"), _evaluation(root, "second")
    assert record["preset"] == reference
    assert "preset" in by_hand_record and by_hand_record["preset"] is None
    # The requirement results sit beside the preset, and only there.
    assert len(record["preset_requirements"]) == 5
    assert "preset_requirements" not in by_hand_record
    assert record["config_sha256"] == by_hand_record["config_sha256"] == preset["config_sha256"]
    canonical = json.dumps(with_preset["config"], sort_keys=True, separators=(",", ":"))
    assert record["config_sha256"] == hashlib.sha256(canonical.encode()).hexdigest()
    assert record["protocol"] == by_hand_record["protocol"] == "legacy (pooled, ego-only)"
    assert record["format_version"] == 1 and record["status"] == "ok"
    assert record["config_file"] is None and by_hand_record["config_file"] == str(by_hand_config)


def test_eval_run_without_a_preset_records_null_and_never_guesses_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root, jsonl = _prepare(tmp_path)
    _import(root, jsonl)
    main(["eval", "run", "synthetic", "--root", str(root)])
    capsys.readouterr()
    # The default config is exactly coperceive-default-v1's, and still no preset is recorded.
    assert _scene_metrics(root, "synthetic")["config"] == _shown(capsys, DEFAULT_PRESET)["config"]
    assert _scene_metrics(root, "synthetic")["preset"] is None
    assert _evaluation(root, "synthetic")["preset"] is None
    # A direct library call that does not ask for the record writes the file as before.
    created = "2026-01-01T00:00:00Z"
    predictions = root / "predictions"
    evaluate_run(root, predictions, "synthetic", DEFAULT_CONFIG, created_utc=created)
    assert "preset" not in _scene_metrics(root, "synthetic")
    evaluate_run(
        root, predictions, "synthetic", DEFAULT_CONFIG, created_utc=created, record_preset=True
    )
    assert _scene_metrics(root, "synthetic")["preset"] is None


def test_eval_report_prints_the_evaluation_preset_line_when_one_is_recorded(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _two_runs(tmp_path)
    preset = _shown(capsys, DEFAULT_PRESET)
    main(["eval", "run", "synthetic", "--root", str(root), "--preset", DEFAULT_PRESET])
    main(["eval", "run", "second", "--root", str(root)])
    capsys.readouterr()
    main(["eval", "report", "synthetic", "--root", str(root)])
    with_preset = capsys.readouterr().out.splitlines()
    main(["eval", "report", "second", "--root", str(root)])
    plain = capsys.readouterr().out.splitlines()
    protocol = "protocol: ranking per_frame, ground truth connected_union (70 m)"
    assert with_preset[0] == plain[0] == protocol
    assert with_preset[1] == f"evaluation preset: {DEFAULT_PRESET} (sha256 {preset['sha256']})"
    assert with_preset[2] == ""
    # The same boxes under the same rules: the preset line is the only difference.
    assert [*with_preset[:1], *with_preset[2:]] == plain
    assert not any("evaluation preset" in line for line in plain)


def test_results_written_before_presets_existed_still_load_and_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root, jsonl = _prepare(tmp_path)
    _import(root, jsonl)
    main(["eval", "run", "synthetic", "--root", str(root)])
    capsys.readouterr()
    main(["eval", "report", "synthetic", "--root", str(root)])
    report = capsys.readouterr().out
    assert "evaluation preset" not in report
    # An older result has no `preset` key at all, in either file.
    run_dir = root / "predictions" / "synthetic"
    for path in (run_dir / "evaluation.json", run_dir / SCENE_ID / "metrics.json"):
        document = json.loads(path.read_text(encoding="utf-8"))
        assert document.pop("preset", "absent") is None
        path.write_text(json.dumps(document), encoding="utf-8")
    main(["eval", "report", "synthetic", "--root", str(root)])
    assert capsys.readouterr().out == report
    main(["eval", "compare", "synthetic", "synthetic", "--root", str(root)])
    assert "+0.000" in capsys.readouterr().out
    record = read_record(root / "predictions", "synthetic")
    assert record is not None and record["status"] == "ok" and "preset" not in record


def test_eval_run_refuses_a_preset_with_a_conflicting_protocol_or_config(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root, jsonl = _prepare(tmp_path)
    _import(root, jsonl)
    capsys.readouterr()
    metrics = root / "predictions" / "synthetic" / SCENE_ID / "metrics.json"

    def refused(*flags: str) -> str:
        with pytest.raises(SystemExit) as caught:
            main(["eval", "run", "synthetic", "--root", str(root), *flags])
        assert caught.value.code == 1
        captured = capsys.readouterr()
        assert captured.out == "" and captured.err.count("\n") == 1
        assert not metrics.exists()
        record = _evaluation(root, "synthetic")
        assert record["status"] == "failed" and record["preset"] is None
        return captured.err

    err = refused("--preset", DEFAULT_PRESET, "--protocol", "legacy")
    assert '--protocol legacy means ranking_scope: "pooled", gt_scope: "ego_only"' in err
    assert f"evaluation preset '{DEFAULT_PRESET}' locks" in err and '"per_frame"' in err
    assert "Drop --protocol to score under the preset" in err and "or drop --preset" in err
    err = refused("--preset", GRIFFIN_PRESET, "--protocol", "default")
    assert "Drop --protocol" in err

    config = tmp_path / "eval.yaml"
    config.write_text("max_range_m: 50\nscore_threshold: 0.4\n", encoding="utf-8")
    err = refused("--preset", DEFAULT_PRESET, "--config", str(config))
    assert f"{config} resolves to max_range_m: 50.0, score_threshold: 0.4" in err
    assert f"'{DEFAULT_PRESET}' locks max_range_m: null, score_threshold: 0.3" in err
    assert "Drop --config to score under the preset" in err and "or drop --preset" in err
    assert "criterion" not in err

    # A config file is compared as resolved, on every key. This one states only the range and
    # the operating point the Griffin preset locks, so it agrees on both; the two scopes it
    # leaves out take the defaults, which the preset does not use, and the file is refused.
    err = refused("--preset", GRIFFIN_PRESET, "--config", str(config))
    resolved = 'ranking_scope: "per_frame", gt_scope: "connected_union"'
    locked = 'ranking_scope: "pooled", gt_scope: "ego_only"'
    assert f"{config} resolves to {resolved} (a key the file does not state" in err
    assert f"'{GRIFFIN_PRESET}' locks {locked}" in err
    assert "max_range_m" not in err and "score_threshold" not in err
    assert "Drop --config to score under the preset" in err and "or drop --preset" in err

    err = refused("--preset", "nope-v1")
    assert "unknown evaluation preset 'nope-v1'" in err and "eval presets list" in err

    # Saying the same thing twice is fine, as it is for --protocol and a config file.
    config.write_text("thresholds: [0.5, 0.7]\ncomm_range_m: 70\n", encoding="utf-8")
    flags = ["--preset", DEFAULT_PRESET, "--protocol", "default", "--config", str(config)]
    main(["eval", "run", "synthetic", "--root", str(root), *flags])
    assert _scene_metrics(root, "synthetic")["preset"]["id"] == DEFAULT_PRESET
    assert _evaluation(root, "synthetic")["config_file"] == str(config)
    flags = ["--preset", "coperceive-legacy-v1", "--protocol", "legacy"]
    main(["eval", "run", "synthetic", "--root", str(root), *flags])
    assert _scene_metrics(root, "synthetic")["preset"]["id"] == "coperceive-legacy-v1"


def test_a_preset_wins_over_the_protocol_recorded_in_run_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Naming a preset is an explicit choice, like --protocol or a config file's protocol:
    the run's recorded default neither changes the locked config nor is called a conflict."""
    root, jsonl = _prepare(tmp_path)
    _import(root, jsonl)
    run_json = root / "predictions" / "synthetic" / "run.json"
    document = json.loads(run_json.read_text(encoding="utf-8"))
    document["provenance"] = {"eval_protocol": "legacy"}
    run_json.write_text(json.dumps(document), encoding="utf-8")

    main(["eval", "run", "synthetic", "--root", str(root), "--preset", DEFAULT_PRESET])
    metrics = _scene_metrics(root, "synthetic")
    assert metrics["config"] == _shown(capsys, DEFAULT_PRESET)["config"]
    assert metrics["config"]["ranking_scope"] == "per_frame"
    assert metrics["preset"]["id"] == DEFAULT_PRESET


# --- a scoring that fails beside an earlier one (docs/spec/predictions.md) ---------------------


def _run_files(root: Path, run_id: str) -> dict[str, bytes]:
    run = root / "predictions" / run_id
    paths = sorted(path for path in run.rglob("*") if path.is_file())
    return {path.relative_to(run).as_posix(): path.read_bytes() for path in paths}


def _scoring_fails(root: Path, capsys: pytest.CaptureFixture[str], *flags: str) -> str:
    capsys.readouterr()
    with pytest.raises(SystemExit) as caught:
        main(["eval", "run", "synthetic", "--root", str(root), *flags])
    assert caught.value.code == 1
    return capsys.readouterr().err


def _failure(root: Path) -> dict[str, Any]:
    path = root / "predictions" / "synthetic" / "evaluation.failed.json"
    return cast(dict[str, Any], json.loads(path.read_text(encoding="utf-8")))


def test_a_scoring_that_cannot_start_leaves_the_earlier_one_as_it_was(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root, jsonl = _prepare(tmp_path)
    _import(root, jsonl)
    main(["eval", "run", "synthetic", "--root", str(root)])
    before = _run_files(root, "synthetic")
    scored = json.loads(before["evaluation.json"])["created_utc"]
    for flags, reason in (
        (("--preset", "nope-v1"), "unknown evaluation preset 'nope-v1'"),
        (("--preset", DEFAULT_PRESET, "--protocol", "legacy"), "Drop --protocol to score"),
    ):
        err = _scoring_fails(root, capsys, *flags)
        after = _run_files(root, "synthetic")
        after.pop("evaluation.failed.json", None)
        assert after == before
        assert reason in err and f"The earlier scoring of run 'synthetic' ({scored}, " in err
        assert "is unchanged: this attempt replaced nothing" in err
        failure = _failure(root)
        assert failure["status"] == "failed" and reason in failure["error"]
        assert failure["command"] == "eval run" and failure["evaluated"] == []
    main(["eval", "report", "synthetic", "--root", str(root)])
    (note, *_) = capsys.readouterr().out.splitlines()
    assert note.startswith("note: the last scoring of synthetic failed (--protocol legacy means")
    assert note.endswith(f"the numbers below are those of the scoring of {scored}")

    # The next scoring that succeeds replaces the results and the note goes.
    main(["eval", "run", "synthetic", "--root", str(root), "--protocol", "legacy"])
    after = _run_files(root, "synthetic")
    assert set(after) == set(before)
    assert _evaluation(root, "synthetic")["protocol"] == "legacy (pooled, ego-only)"
    assert _scene_metrics(root, "synthetic")["config"]["ranking_scope"] == "pooled"
    capsys.readouterr()
    main(["eval", "report", "synthetic", "--root", str(root)])
    assert "the last scoring" not in capsys.readouterr().out


def test_a_scene_that_fails_replaces_nothing_while_every_scene_of_the_earlier_scoring_is_good(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root, jsonl = _prepare(tmp_path)
    _import(root, jsonl)
    main(["eval", "run", "synthetic", "--root", str(root)])
    before = _run_files(root, "synthetic")
    flags = ("--scenes", f"{SCENE_ID},nope", "--protocol", "legacy")
    err = _scoring_fails(root, capsys, *flags)
    after = _run_files(root, "synthetic")
    after.pop("evaluation.failed.json", None)
    assert after == before
    assert "1 of 2 scenes could not be scored, so the earlier scoring of run 'synthetic'" in err
    failure = _failure(root)
    assert (failure["status"], failure["error"]) == ("errors", None)
    assert failure["evaluated"] == [SCENE_ID] and failure["errors"][0].startswith("nope: ")

    # Without a good record the scenes that could be scored are written, as for a first scoring.
    run = root / "predictions" / "synthetic"
    (run / "evaluation.json").write_text("{ not JSON", encoding="utf-8")
    assert "earlier scoring" not in _scoring_fails(root, capsys, *flags)
    assert _evaluation(root, "synthetic")["status"] == "errors"
    assert _scene_metrics(root, "synthetic")["config"]["ranking_scope"] == "pooled"
    assert set(_run_files(root, "synthetic")) == set(before)
    # A record with errors gives way to another one with errors, but not to a failure.
    err = _scoring_fails(root, capsys, "--scenes", f"{SCENE_ID},nope")
    assert "earlier scoring" not in err
    assert _scene_metrics(root, "synthetic")["config"]["ranking_scope"] == "per_frame"
    before = _run_files(root, "synthetic")
    assert "is unchanged" in _scoring_fails(root, capsys, "--preset", "nope-v1")
    after = _run_files(root, "synthetic")
    assert json.loads(after.pop("evaluation.failed.json"))["status"] == "failed"
    assert after == before


def test_a_scoring_that_finds_no_scene_with_boxes_leaves_the_earlier_one_as_it_was(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root, jsonl = _prepare(tmp_path)
    _import(root, jsonl)
    main(["eval", "run", "synthetic", "--root", str(root)])
    before = _run_files(root, "synthetic")
    write_scene(replace(cooperative_scene(), scene_id="coop2"), root / "coop2")
    err = _scoring_fails(root, capsys, "--scenes", "coop2")
    after = _run_files(root, "synthetic")
    after.pop("evaluation.failed.json", None)
    assert after == before
    reason = "no scene of this run was scored: none of the selected scenes has boxes"
    assert reason in err and "is unchanged: this attempt replaced nothing" in err
    failure = _failure(root)
    assert failure["status"] == "failed" and reason in failure["error"]


def test_a_scoring_clears_the_folder_that_a_killed_one_left(tmp_path: Path) -> None:
    root, jsonl = _prepare(tmp_path)
    _import(root, jsonl)
    left = root / "predictions" / "synthetic" / SCENE_ID / ".scoring-killed"
    left.mkdir()
    (left / "metrics.json").write_text("{", encoding="utf-8")
    main(["eval", "run", "synthetic", "--root", str(root)])
    assert not left.exists()
    assert _evaluation(root, "synthetic")["status"] == "ok"


def test_a_failure_older_than_the_record_is_not_the_last_scoring(tmp_path: Path) -> None:
    from coperceive.evaluation.scoring import read_failure

    run = tmp_path / "r"
    run.mkdir()
    failure = {"status": "failed", "created_utc": "2026-12-30T10:00:00Z"}
    (run / "evaluation.failed.json").write_text(json.dumps(failure), encoding="utf-8")
    assert read_failure(tmp_path, "r") is None  # nothing was kept
    for created, last in (
        ("2026-12-30T09:59:59Z", failure),
        ("2026-12-30T10:00:00Z", failure),
        ("2026-12-30T10:00:01Z", None),
    ):
        record = {"status": "ok", "created_utc": created}
        (run / "evaluation.json").write_text(json.dumps(record), encoding="utf-8")
        assert read_failure(tmp_path, "r") == last
    (run / "evaluation.failed.json").write_text("{", encoding="utf-8")
    assert read_failure(tmp_path, "r") is None


# --- an evaluation preset's requirements against run.json (docs/eval.md) -----------------------

REQUIREMENT_NAMES = ["dataset", "split", "classes", "noise", "min_prediction_score"]


def _edit_run_json(root: Path, run_id: str, **changes: object) -> None:
    path = root / "predictions" / run_id / "run.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document.update(changes)
    path.write_text(json.dumps(document), encoding="utf-8")


def _results(root: Path, run_id: str) -> dict[str, str]:
    record = _evaluation(root, run_id)
    assert [item["requirement"] for item in record["preset_requirements"]] == REQUIREMENT_NAMES
    return {item["requirement"]: item["result"] for item in record["preset_requirements"]}


def test_eval_run_reports_each_requirement_as_matches_contradicts_or_not_reported(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A run that contradicts its preset is scored with a warning; a run that records what
    the preset declares matches; what run.json does not record is "not reported"."""
    root = _two_runs(tmp_path)
    capsys.readouterr()

    # `synthetic`: imported boxes, so no provenance, and classes the preset does not declare.
    main(["eval", "run", "synthetic", "--root", str(root), "--preset", GRIFFIN_PRESET])
    lines = capsys.readouterr().out.splitlines()
    reference = next(i for i, line in enumerate(lines) if line.startswith("evaluation preset: "))
    reported = lines[reference + 1 : reference + 6]
    assert [line.split(":")[0] for line in reported] == [
        "requirement dataset griffin-25m",
        "requirement split val",
        "requirement classes car/bicycle/pedestrian",
        "requirement noise none",
        "requirement min prediction score 0.05",
    ]
    assert reported[2].startswith(
        "requirement classes car/bicycle/pedestrian: contradicts (run.json categories: "
    )
    warning = lines[reference + 6]
    assert warning.startswith("warning: run 'synthetic' contradicts 1 requirement of ")
    assert f"evaluation preset '{GRIFFIN_PRESET}' (classes)" in warning
    strict = f"`coperceive eval run --preset {GRIFFIN_PRESET} --strict-requirements`"
    assert warning.endswith(f"; {strict} makes this an error.")
    assert len(lines) == reference + 7
    assert _results(root, "synthetic") == {
        "dataset": "not reported",
        "split": "not reported",
        "classes": "contradicts",
        "noise": "not reported",
        "min_prediction_score": "not reported",
    }
    record = _evaluation(root, "synthetic")
    assert record["status"] == "ok" and record["preset"]["id"] == GRIFFIN_PRESET
    classes = record["preset_requirements"][2]
    assert classes["declared"] == ["car", "bicycle", "pedestrian"]
    assert classes["recorded"] == list(read_run_meta(root / "predictions", "synthetic").categories)
    assert classes["detail"].startswith("run.json categories: ")
    assert _scene_metrics(root, "synthetic")["preset"]["id"] == GRIFFIN_PRESET

    # `second`: run.json records the preset's classes and a plugin's noise-free report.
    _edit_run_json(
        root,
        "second",
        categories=["pedestrian", "car", "bicycle"],
        provenance={"eval_noise": "none"},
    )
    flags = ["--preset", GRIFFIN_PRESET, "--strict-requirements"]
    main(["eval", "run", "second", "--root", str(root), *flags])
    out = capsys.readouterr().out
    assert "requirement classes car/bicycle/pedestrian: matches (run.json categories: " in out
    assert "requirement noise none: matches (run.json provenance.eval_noise: none)" in out
    assert "warning: run" not in out
    assert _results(root, "second") == {
        "dataset": "not reported",
        "split": "not reported",
        "classes": "matches",
        "noise": "matches",
        "min_prediction_score": "not reported",
    }

    # A preset that declares nothing has no requirement line and an empty result list.
    main(["eval", "run", "second", "--root", str(root), "--preset", DEFAULT_PRESET])
    assert "requirement " not in capsys.readouterr().out
    assert _evaluation(root, "second")["preset_requirements"] == []
    # Without a preset the record is written as before: no such key.
    main(["eval", "run", "second", "--root", str(root)])
    assert "requirement " not in capsys.readouterr().out
    assert "preset_requirements" not in _evaluation(root, "second")


def test_strict_requirements_stops_a_contradicting_run_before_it_is_scored(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root, jsonl = _prepare(tmp_path)
    _import(root, jsonl)
    capsys.readouterr()
    metrics = root / "predictions" / "synthetic" / SCENE_ID / "metrics.json"

    with pytest.raises(SystemExit) as caught:
        main(["eval", "run", "synthetic", "--root", str(root), "--strict-requirements"])
    assert caught.value.code == 1
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err.count("\n") == 1
    assert "--strict-requirements needs --preset" in captured.err
    assert "eval presets list" in captured.err and "or drop --strict-requirements" in captured.err
    assert not metrics.exists()

    flags = ["--preset", GRIFFIN_PRESET, "--strict-requirements"]
    with pytest.raises(SystemExit) as caught:
        main(["eval", "run", "synthetic", "--root", str(root), *flags])
    assert caught.value.code == 1
    captured = capsys.readouterr()
    # Strict mode stops the scoring, not the report: the preset and every result are
    # printed, the ones that match or are not reported too. No line says anything was
    # evaluated, and the error is one line.
    printed = captured.out.splitlines()
    assert printed[0].startswith(f"evaluation preset: {GRIFFIN_PRESET} (sha256 ")
    assert [line.split(":")[0] for line in printed[1:]] == [
        "requirement dataset griffin-25m",
        "requirement split val",
        "requirement classes car/bicycle/pedestrian",
        "requirement noise none",
        "requirement min prediction score 0.05",
    ]
    assert ": contradicts (run.json categories: " in printed[3]
    assert sum(": not reported (" in line for line in printed) == 4
    assert captured.err.count("\n") == 1
    assert "run 'synthetic' contradicts 1 requirement of evaluation preset" in captured.err
    classes = "classes: the preset declares car/bicycle/pedestrian, run.json categories: "
    assert classes in captured.err
    assert "--strict-requirements is set, so nothing was scored" in captured.err
    assert "drop --strict-requirements to score with a warning" in captured.err
    assert not metrics.exists()
    # The record of the refusal: nothing was scored, so no preset and no config, and the
    # results the refusal rests on are kept.
    record = _evaluation(root, "synthetic")
    assert record["status"] == "failed" and record["preset"] is None
    assert record["config_sha256"] is None and record["evaluated"] == []
    assert "contradicts 1 requirement" in record["error"]
    assert _results(root, "synthetic") == {
        "dataset": "not reported",
        "split": "not reported",
        "classes": "contradicts",
        "noise": "not reported",
        "min_prediction_score": "not reported",
    }
    # Any other failure records no results: an unknown preset has no requirements to set
    # the run against.
    with pytest.raises(SystemExit):
        main(["eval", "run", "synthetic", "--root", str(root), "--preset", "nope-v1"])
    capsys.readouterr()
    unknown = _evaluation(root, "synthetic")
    assert unknown["status"] == "failed" and "preset_requirements" not in unknown

    # The same run without the flag is scored, with the warning. A requirement that is only
    # "not reported" is never an error, strict or not.
    main(["eval", "run", "synthetic", "--root", str(root), "--preset", GRIFFIN_PRESET])
    assert "warning: run 'synthetic' contradicts 1 requirement" in capsys.readouterr().out
    assert metrics.is_file()
    _edit_run_json(root, "synthetic", categories=["car", "bicycle", "pedestrian"])
    main(["eval", "run", "synthetic", "--root", str(root), *flags])
    assert "requirement noise none: not reported" in capsys.readouterr().out
    assert _evaluation(root, "synthetic")["status"] == "ok"
