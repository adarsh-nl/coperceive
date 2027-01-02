# SPDX-License-Identifier: Apache-2.0
"""Breakdowns for ``coperceive eval compare`` on a hand-built scene.

The scene has three vehicle boxes and known predictions, so the pooled AP in
each distance, occlusion and agent bin is fixed before the code runs. No
dataset frame is used.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import cast

import pytest
from coperceive.cli import main
from coperceive.diagnostics import shared_objects
from coperceive.evaluation.predictions import PredictionBox, RunMeta, write_run
from coperceive.evaluation.presets import get_preset
from coperceive.evaluation.report import (
    Row,
    collect,
    preset_warning,
    render_compare,
    run_presets_json,
)
from coperceive.evaluation.schemautil import SchemaError, validate_schema
from coperceive.model import (
    SCHEMA_VERSION,
    Agent,
    AgentType,
    Annotation,
    BoxFrame,
    Clock,
    Scene,
    StampedPose,
)
from coperceive.se3 import SE3
from coperceive.store import write_scene

from tests.cooperative import cooperative_scene
from tests.eval_fixture import synthetic_predictions

SCENE = "bins"
ROOT = Path(__file__).parents[1]
SCHEMA = json.loads((ROOT / "docs/spec/compare.schema.json").read_text(encoding="utf-8"))


def _scene() -> Scene:
    identity = SE3.identity()
    agents = (
        Agent(
            "vehicle",
            AgentType.VEHICLE,
            (StampedPose(0, identity),),
            (("name", "car"),),
        ),
        Agent(
            "uav",
            AgentType.UAV,
            (StampedPose(0, identity.translation(5.0, 5.0, 25.0)),),
            (("name", "quad"),),
        ),
    )
    annotations = (
        Annotation(
            "vehicle",
            0,
            "near",
            "car",
            (10.0, 0.0, 0.0),
            (4.0, 2.0, 1.5),
            identity,
            1.0,
            BoxFrame.WORLD,
        ),
        Annotation(
            "vehicle",
            0,
            "ped",
            "pedestrian",
            (40.0, 0.0, 0.0),
            (0.6, 0.6, 1.7),
            identity,
            0.1,
            BoxFrame.WORLD,
        ),
        Annotation(
            "vehicle",
            0,
            "far",
            "car",
            (60.0, 0.0, 0.0),
            (4.0, 2.0, 1.5),
            identity,
            None,
            BoxFrame.WORLD,
        ),
        Annotation(
            "uav",
            0,
            "near",
            "car",
            (10.0, 0.0, 0.0),
            (4.0, 2.0, 1.5),
            identity,
            1.0,
            BoxFrame.WORLD,
        ),
    )
    return Scene(
        SCHEMA_VERSION,
        SCENE,
        "world",
        Clock("us", "synthetic breakdown scene"),
        agents,
        (),
        annotations,
        shared_objects(annotations),
    )


def _box(category: str, score: float, center: tuple[float, float, float]) -> PredictionBox:
    return PredictionBox(
        SCENE,
        "vehicle",
        "fused",
        0,
        category,
        score,
        None,
        center,
        (4.0, 2.0, 1.5) if category == "car" else (0.6, 0.6, 1.7),
        SE3.identity(),
        BoxFrame.WORLD,
    )


def _meta(run_id: str) -> RunMeta:
    return RunMeta(
        run_id,
        "fixture",
        "constant",
        ("car", "pedestrian"),
        (("fused", "cooperative"),),
        "2026-11-02T00:00:00Z",
    )


def prepare_breakdown_scene(tmp_path: Path) -> Path:
    root = tmp_path / "scenes"
    write_scene(_scene(), root / SCENE)
    predictions = root / "predictions"
    write_run(
        predictions,
        "det-a",
        _meta("det-a"),
        (_box("car", 0.9, (10.0, 0.0, 0.0)), _box("car", 0.4, (0.0, 80.0, 0.0))),
    )
    write_run(
        predictions,
        "det-b",
        _meta("det-b"),
        (_box("car", 0.9, (10.0, 0.0, 0.0)), _box("pedestrian", 0.8, (40.0, 0.0, 0.0))),
    )
    write_run(predictions, "det-c", _meta("det-c"), (_box("car", 0.9, (10.0, 0.0, 0.0)),))
    return root


def evaluate_run(root: Path, run_id: str) -> None:
    main(["eval", "run", run_id, "--root", str(root)])


_prepare = prepare_breakdown_scene
_eval = evaluate_run


def _as_dict(value: object) -> dict[str, object]:
    assert isinstance(value, dict)
    return cast(dict[str, object], value)


def _as_list(value: object) -> list[object]:
    assert isinstance(value, list)
    return cast(list[object], value)


def _cell(
    document: dict[str, object], dimension: str, label: str, run_id: str
) -> dict[str, object]:
    outputs = _as_list(document["outputs"])
    assert len(outputs) == 1
    output = _as_dict(outputs[0])
    breakdowns = _as_dict(output["breakdowns"])
    for row in _as_list(breakdowns[dimension]):
        item = _as_dict(row)
        if item["bin"] == label:
            return _as_dict(_as_dict(item["runs"])[run_id])
    raise AssertionError(f"no bin {label}")


def _mean(cell: dict[str, object]) -> tuple[object, object, object]:
    point = _as_dict(_as_dict(cell["ap"])["0.5"])
    return point["mean"], point["note"], point["n_objects"]


def test_distance_occlusion_and_agent_bins_match_the_hand_count(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _prepare(tmp_path)
    _eval(root, "det-a")
    _eval(root, "det-b")
    capsys.readouterr()
    assert (root / "predictions" / "det-a" / SCENE / "outcomes.json").is_file()

    rows_a = collect(root, root / "predictions", "det-a")
    rows_b = collect(root, root / "predictions", "det-b")
    main(["eval", "compare", "det-a", "det-b", "--root", str(root)])
    legacy = capsys.readouterr().out
    assert legacy == render_compare(rows_a, rows_b, (0.5, 0.7))

    destination = tmp_path / "compare.json"
    main(
        [
            "eval",
            "compare",
            "det-a",
            "det-b",
            "--root",
            str(root),
            "--by",
            "distance,occlusion,agents,class,scene",
            "--json",
            str(destination),
        ]
    )
    captured = capsys.readouterr()
    assert captured.out.startswith(legacy)
    assert "no objects" in captured.out
    assert f"wrote {destination}" in captured.err
    document = json.loads(destination.read_text(encoding="utf-8"))
    validate_schema(document, SCHEMA)
    golden = ROOT / "tests/fixtures/eval/compare_golden.json"
    assert destination.read_text(encoding="utf-8") == golden.read_text(encoding="utf-8")
    again = destination.read_text(encoding="utf-8")
    destination.write_text("")
    main(
        [
            "eval",
            "compare",
            "det-a",
            "det-b",
            "--root",
            str(root),
            "--by",
            "distance,occlusion,agents,class,scene",
            "--json",
            str(destination),
        ]
    )
    assert destination.read_text(encoding="utf-8") == again

    near_a = _cell(document, "distance", "0-30m", "det-a")
    near_b = _cell(document, "distance", "0-30m", "det-b")
    assert _mean(near_a) == (1.0, None, 1)
    assert _mean(near_b) == (1.0, None, 1)
    assert _mean(_cell(document, "distance", "30-50m", "det-a")) == (0.0, None, 1)
    assert _mean(_cell(document, "distance", "30-50m", "det-b")) == (1.0, None, 1)
    assert _mean(_cell(document, "distance", "50m+", "det-a")) == (0.0, None, 1)
    assert _mean(_cell(document, "distance", "50m+", "det-b")) == (0.0, None, 1)

    partial = _cell(document, "occlusion", "partial", "det-a")
    assert _mean(partial) == (None, "no objects", 0)
    assert partial["n_objects"] == 0
    assert _mean(_cell(document, "occlusion", "heavy", "det-a")) == (0.0, None, 1)
    assert _mean(_cell(document, "occlusion", "heavy", "det-b")) == (1.0, None, 1)
    assert _mean(_cell(document, "occlusion", "clear", "det-a")) == (1.0, None, 1)
    assert _mean(_cell(document, "occlusion", "unknown", "det-a")) == (0.0, None, 1)

    assert _mean(_cell(document, "agents", "2", "det-a")) == (1.0, None, 1)
    assert _mean(_cell(document, "agents", "1", "det-b")) == (0.5, None, 2)
    assert _mean(_cell(document, "class", "car", "det-a")) == (0.5, None, 2)
    assert _mean(_cell(document, "class", "pedestrian", "det-b")) == (1.0, None, 1)
    assert _mean(_cell(document, "scene", SCENE, "det-a")) == (0.25, None, 3)
    assert _mean(_cell(document, "scene", SCENE, "det-b")) == (0.75, None, 3)

    objects = _as_list(document["objects"])
    keys = [_as_dict(item)["key"] for item in objects]
    assert keys[:3] == [
        f"gt:{SCENE}:vehicle:0:0",
        f"gt:{SCENE}:vehicle:0:1",
        f"gt:{SCENE}:vehicle:0:2",
    ]
    gt_near = _as_dict(objects[0])
    assert gt_near["agent_count"] == 2
    assert gt_near["distance_m"] == 10.0
    runs = _as_dict(gt_near["runs"])
    assert _as_dict(_as_dict(runs["det-a"])["fused"])["outcome"] == "tp"
    assert _as_dict(_as_dict(runs["det-a"])["fused"])["centre_error_m"] == 0.0
    ped = _as_dict(objects[1])
    ped_runs = _as_dict(ped["runs"])
    assert _as_dict(_as_dict(ped_runs["det-a"])["fused"])["outcome"] == "fn"
    assert ped["occlusion"] == "heavy"
    fps = [_as_dict(item) for item in objects if _as_dict(item)["kind"] == "fp"]
    assert len(fps) == 1
    assert fps[0]["key"] == f"fp:det-a:{SCENE}:vehicle:fused:0:1"
    assert fps[0]["outcome"] == "fp"


def test_empty_distance_bin_says_no_objects(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _prepare(tmp_path)
    _eval(root, "det-a")
    capsys.readouterr()
    destination = tmp_path / "compare.json"
    main(
        [
            "eval",
            "compare",
            "det-a",
            "det-a",
            "--root",
            str(root),
            "--by",
            "distance",
            "--distance-bins",
            "0,5,30,50",
            "--json",
            str(destination),
        ]
    )
    capsys.readouterr()
    document = json.loads(destination.read_text(encoding="utf-8"))
    cell = _cell(document, "distance", "0-5m", "det-a")
    assert _mean(cell) == (None, "no objects", 0)
    point = _as_dict(_as_dict(cell["ap"])["0.5"])
    assert point["mean"] != 0


def test_from_scores_uses_outcomes_and_falls_back(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _prepare(tmp_path)
    _eval(root, "det-a")
    _eval(root, "det-b")
    capsys.readouterr()
    scored = tmp_path / "scored.json"
    opened = tmp_path / "opened.json"
    main(
        [
            "eval",
            "compare",
            "det-a",
            "det-b",
            "--root",
            str(root),
            "--from-scores",
            "--json",
            str(scored),
        ]
    )
    main(["eval", "compare", "det-a", "det-b", "--root", str(root), "--json", str(opened)])
    capsys.readouterr()
    left = json.loads(scored.read_text(encoding="utf-8"))
    right = json.loads(opened.read_text(encoding="utf-8"))
    assert left["distance_source"] == "outcomes"
    assert right["distance_source"] == "scene"
    assert _mean(_cell(left, "distance", "0-30m", "det-a")) == _mean(
        _cell(right, "distance", "0-30m", "det-a")
    )
    for run_id in ("det-a", "det-b"):
        (root / "predictions" / run_id / SCENE / "outcomes.json").unlink()
    fallback = tmp_path / "fallback.json"
    main(
        [
            "eval",
            "compare",
            "det-a",
            "det-b",
            "--root",
            str(root),
            "--from-scores",
            "--json",
            str(fallback),
        ]
    )
    document = json.loads(fallback.read_text(encoding="utf-8"))
    assert document["distance_source"] == "unavailable"
    assert _mean(_cell(document, "distance", "0-30m", "det-a")) == (None, "no objects", 0)
    assert _cell(document, "distance", "unknown", "det-a")["n_objects"] == 3


def test_three_runs_render_and_a_fifth_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _prepare(tmp_path)
    for run_id in ("det-a", "det-b", "det-c"):
        _eval(root, run_id)
    capsys.readouterr()
    main(["eval", "compare", "det-a", "det-b", "det-c", "--root", str(root)])
    out = capsys.readouterr().out
    assert "| run | gt |" in out
    assert "## det-c" in out
    assert "| det-a |" in out
    with pytest.raises(SystemExit) as caught:
        main(["eval", "compare", "det-a", "--root", str(root)])
    assert caught.value.code == 1
    with pytest.raises(SystemExit) as caught:
        main(["eval", "compare", "det-a", "det-b", "det-c", "det-a", "det-b", "--root", str(root)])
    assert caught.value.code == 1


def test_two_run_markdown_on_the_cooperative_fixture_is_unchanged(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    scene = cooperative_scene()
    root = tmp_path / "scenes"
    write_scene(scene, root / scene.scene_id)
    meta, boxes = synthetic_predictions(scene)
    write_run(root / "predictions", meta.run_id, meta, boxes)
    main(["eval", "run", meta.run_id, "--root", str(root)])
    capsys.readouterr()
    rows = collect(root, root / "predictions", meta.run_id)
    main(["eval", "compare", meta.run_id, meta.run_id, "--root", str(root)])
    assert capsys.readouterr().out == render_compare(rows, rows, (0.5, 0.7))


def test_schema_rejects_a_document_without_the_format() -> None:
    with pytest.raises(SchemaError):
        validate_schema({"format_version": 1}, SCHEMA)


# --- evaluation presets in a comparison (docs/eval.md, Evaluation presets) --------------------

IOU = "griffin-25m-acceptance-iou-v1"
IOU_MAPPED = "griffin-25m-acceptance-iou-mapped-v1"
# The top-level keys of compare.json before `run_presets` and `warnings` existed, in order.
KEYS_WITHOUT_PRESETS = [
    "format",
    "format_version",
    "runs",
    "thresholds",
    "distance_edges_m",
    "visibility_edges",
    "breakdowns",
    "distance_source",
    "definitions",
    "protocol",
    "outputs",
    "objects",
]


def _score(root: Path, run_id: str, *flags: str) -> None:
    main(["eval", "run", run_id, "--root", str(root), *flags])


def _compared(
    root: Path, capsys: pytest.CaptureFixture[str], *runs: str
) -> tuple[str, dict[str, object], bytes]:
    """stdout of ``eval compare``, and compare.json decoded and as written."""
    capsys.readouterr()
    path = root.parent / "compare.json"
    main(["eval", "compare", *runs, "--root", str(root), "--json", str(path)])
    data = path.read_bytes()
    return capsys.readouterr().out, _as_dict(json.loads(data)), data


def _reference(preset_id: str) -> dict[str, str]:
    return {"id": preset_id, "sha256": get_preset(preset_id).sha256}


def _warning_lines(out: str) -> list[str]:
    return [line for line in out.splitlines() if line.startswith("warning:")]


def test_runs_scored_under_different_evaluation_presets_compare_with_a_warning(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Two Griffin acceptance presets share thresholds and protocol, so they are compared:
    the existing note names the config key that differs, and a warning names the presets."""
    root = _prepare(tmp_path)
    _score(root, "det-a", "--preset", IOU)
    _score(root, "det-b", "--preset", IOU_MAPPED)
    out, document, _data = _compared(root, capsys, "det-a", "det-b")
    (note,) = [line for line in out.splitlines() if line.startswith("note:")]
    assert "different configs" in note and "gt_class_map" in note
    (warning,) = _warning_lines(out)
    assert "runs 'det-a' and 'det-b' were scored under different evaluation presets" in warning
    assert f"det-a: {IOU} sha256 {get_preset(IOU).sha256[:12]}" in warning
    assert f"det-b: {IOU_MAPPED} sha256 {get_preset(IOU_MAPPED).sha256[:12]}" in warning
    # What it means, and what to do about it.
    assert "the differences below include the effect of that" in warning
    assert "`coperceive eval run --preset <id>` again on both runs with one" in warning
    assert out.index(note) < out.index(warning) < out.index("| scene |")
    entry = {
        "kind": "evaluation_preset_differs",
        "runs": ["det-a", "det-b"],
        "difference": "id",
        "message": warning,
    }
    assert document["warnings"] == [entry]
    assert document["run_presets"] == [
        {"run": "det-a", "presets": [_reference(IOU)]},
        {"run": "det-b", "presets": [_reference(IOU_MAPPED)]},
    ]
    validate_schema(document, SCHEMA)
    # The new keys sit after `protocol`; every other key is where it was.
    without = [key for key in document if key not in ("run_presets", "warnings")]
    assert without == KEYS_WITHOUT_PRESETS
    assert list(document)[10:12] == ["run_presets", "warnings"]


def test_a_preset_beside_no_preset_and_two_hashes_of_one_id_are_warned_about(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _prepare(tmp_path)
    _score(root, "det-a", "--preset", IOU)
    # The same rules from a config file: equal configs, so no note, and no preset recorded.
    config = tmp_path / "eval.yaml"
    config.write_text("protocol: legacy\nmax_range_m: 50\nscore_threshold: 0.4\n", encoding="utf-8")
    _score(root, "det-b", "--config", str(config))
    out, document, _data = _compared(root, capsys, "det-a", "det-b")
    assert "note:" not in out
    (warning,) = _warning_lines(out)
    assert "runs 'det-a' and 'det-b' do not both record an evaluation preset" in warning
    assert f"det-a: {IOU} sha256 " in warning and "det-b: no evaluation preset" in warning
    (entry,) = _as_list(document["warnings"])
    assert _as_dict(entry)["difference"] == "missing"
    assert document["run_presets"] == [
        {"run": "det-a", "presets": [_reference(IOU)]},
        {"run": "det-b", "presets": [None]},
    ]
    validate_schema(document, SCHEMA)

    # One id under two hashes: a result scored by a build whose preset had other content.
    _score(root, "det-b", "--preset", IOU)
    other = "0" * 64
    for path in (root / "predictions" / "det-b").glob("*/metrics.json"):
        metrics = json.loads(path.read_text(encoding="utf-8"))
        metrics["preset"]["sha256"] = other
        path.write_text(json.dumps(metrics), encoding="utf-8")
    out, document, _data = _compared(root, capsys, "det-a", "det-b")
    (warning,) = _warning_lines(out)
    assert "record the same evaluation preset id with different hashes" in warning
    assert f"det-b: {IOU} sha256 000000000000" in warning
    assert _as_dict(_as_list(document["warnings"])[0])["difference"] == "sha256"
    validate_schema(document, SCHEMA)

    # Three runs: each later run is set against the first, as the note is.
    _score(root, "det-c", "--preset", IOU)
    out, document, _data = _compared(root, capsys, "det-a", "det-b", "det-c")
    assert len(_warning_lines(out)) == 1 and "'det-a' and 'det-b'" in _warning_lines(out)[0]
    assert len(_as_list(document["run_presets"])) == 3
    validate_schema(document, SCHEMA)

    # A preset under another protocol is still refused: the warning replaces no refusal.
    _score(root, "det-b", "--preset", "coperceive-default-v1")
    capsys.readouterr()
    with pytest.raises(SystemExit) as caught:
        main(["eval", "compare", "det-a", "det-b", "--root", str(root)])
    assert caught.value.code == 1
    captured = capsys.readouterr()
    assert "different protocols" in captured.err and "warning:" not in captured.out

    # So is a preset with another threshold list (centre distances beside BEV IoU): the
    # other refusal, again with no warning in its place.
    _score(root, "det-b", "--preset", "griffin-25m-acceptance-centre-v1")
    capsys.readouterr()
    with pytest.raises(SystemExit) as caught:
        main(["eval", "compare", "det-a", "det-b", "--root", str(root)])
    assert caught.value.code == 1
    captured = capsys.readouterr()
    assert "run 'det-b' thresholds " in captured.err and " differ from 'det-a' " in captured.err
    assert "different protocols" not in captured.err and "warning:" not in captured.out


def test_equal_or_no_evaluation_presets_compare_without_a_warning(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Without presets compare.json and the Markdown are what they were. With one preset
    on both runs the Markdown is the same text, and compare.json only gains `run_presets`."""
    root = _prepare(tmp_path)
    _score(root, "det-a")
    _score(root, "det-b")
    plain_out, plain, plain_bytes = _compared(root, capsys, "det-a", "det-b")
    assert "warning:" not in plain_out and "evaluation preset" not in plain_out
    assert list(plain) == KEYS_WITHOUT_PRESETS
    validate_schema(plain, SCHEMA)

    # coperceive-default-v1 locks exactly the default config: the numbers do not move.
    default = "coperceive-default-v1"
    _score(root, "det-a", "--preset", default)
    _score(root, "det-b", "--preset", default)
    out, document, _data = _compared(root, capsys, "det-a", "det-b")
    assert out == plain_out
    assert "warnings" not in document
    assert document.pop("run_presets") == [
        {"run": "det-a", "presets": [_reference(default)]},
        {"run": "det-b", "presets": [_reference(default)]},
    ]
    assert (json.dumps(document, indent=2) + "\n").encode("utf-8") == plain_bytes


def test_a_run_whose_scenes_record_different_presets_is_a_mixed_difference() -> None:
    """Scoring some scenes again with ``--scenes`` under another preset leaves a run that was
    not scored under one rule set. It agrees with no run, not even with an equal one."""
    iou, mapped = get_preset(IOU), get_preset(IOU_MAPPED)

    def rows(*presets: tuple[str, str] | None) -> list[Row]:
        return [
            Row(f"scene-{index}", "ego", "fused", {}, preset=preset)
            for index, preset in enumerate(presets)
        ]

    one = rows((iou.id, iou.sha256), (iou.id, iou.sha256))
    partly = rows((iou.id, iou.sha256), (mapped.id, mapped.sha256), None)
    assert preset_warning("det-a", one, "det-b", one) is None
    assert preset_warning("det-a", rows(None), "det-b", rows(None, None)) is None
    for left, right in ((one, partly), (partly, one), (partly, partly)):
        warning = preset_warning("det-a", left, "det-b", right)
        assert warning is not None and warning["difference"] == "mixed"
        assert warning["kind"] == "evaluation_preset_differs"
        message = str(warning["message"])
        assert message.startswith("warning: runs 'det-a' and 'det-b' were not each scored ")
        assert "under one evaluation preset (det-a: " in message
        assert f"{mapped.id} sha256 {mapped.sha256[:12]}, no evaluation preset" in message
    assert run_presets_json([("det-a", one), ("det-b", partly)]) == [
        {"run": "det-a", "presets": [_reference(IOU)]},
        {"run": "det-b", "presets": [_reference(IOU), _reference(IOU_MAPPED), None]},
    ]
    assert run_presets_json([("det-a", rows(None)), ("det-b", rows(None))]) is None


def test_the_compare_schema_keeps_old_documents_valid_and_closes_the_new_objects() -> None:
    document: dict[str, object] = {
        "format": "coperceive-compare",
        "format_version": 1,
        "runs": ["a", "b"],
        "thresholds": [0.5],
        "distance_edges_m": [0.0, 30.0],
        "visibility_edges": [0.2],
        "breakdowns": [],
        "distance_source": "scene",
        "definitions": {"distance": "", "occlusion": "", "agents": "", "reference_agent": ""},
        "outputs": [],
        "objects": [],
    }
    validate_schema(document, SCHEMA)  # written before `protocol`, `run_presets`, `warnings`
    reference = {"id": "coperceive-default-v1", "sha256": "ab" * 32}
    warning = {"kind": "evaluation_preset_differs", "runs": ["a", "b"], "difference": "missing"}
    document["run_presets"] = [
        {"run": "a", "presets": [reference]},
        {"run": "b", "presets": [None, reference]},
    ]
    other = {"kind": "scene_preparation_differs", "runs": ["a", "b"], "difference": "boxes_from"}
    document["warnings"] = [{**entry, "message": "warning: ..."} for entry in (warning, other)]
    validate_schema(document, SCHEMA)
    refused: tuple[dict[str, object], ...] = (
        {"run_presets": [{"run": "a"}]},
        {"run_presets": [{"run": "a", "presets": [{"id": "x-v1"}]}]},
        {"run_presets": [{"run": "a", "presets": [None], "note": "x"}]},
        {"warnings": [warning]},
        {"warnings": [{**warning, "message": "m", "difference": "other"}]},
        {"warnings": [{**warning, "message": "m", "kind": "other"}]},
    )
    for broken in refused:
        with pytest.raises(SchemaError):
            validate_schema({**document, **broken}, SCHEMA)


def test_object_keys_do_not_depend_on_the_run(tmp_path: Path) -> None:
    _prepare(tmp_path)
    scene = _scene()
    from coperceive.evaluation.outcomes import gt_key, records_from_rows

    rows = (
        {
            "kind": "gt",
            "agent_id": "vehicle",
            "source": "fused",
            "time_us": 0,
            "row": 0,
            "category": "car",
            "track_id": "near",
            "status": "tp",
            "cx": 10.0,
            "cy": 0.0,
            "cz": 0.0,
            "length": 4.0,
            "width": 2.0,
            "height": 1.5,
            "qw": 1.0,
            "qx": 0.0,
            "qy": 0.0,
            "qz": 0.0,
            "visibility": 1.0,
            "seen_by_other_gt": True,
            "pair_id": 0,
            "iou_bev": 1.0,
            "centre_error_m": 0.0,
            "yaw_error_deg": 0.0,
            "status_at_0": None,
        },
    )
    first = records_from_rows(scene, rows, run_id="det-a", scene_id=SCENE)
    second = records_from_rows(scene, rows, run_id="det-b", scene_id=SCENE)
    assert first[0].key == second[0].key == gt_key(SCENE, "vehicle", 0, 0)
    assert "det-a" not in first[0].key
