# SPDX-License-Identifier: Apache-2.0
"""``coperceive eval budget``: accuracy against measured bytes per frame.

The runs are those of ``tests/budget_fixture.py``. The numbers expected here are worked out by
hand from its tables and never computed with the module under test.
"""

from __future__ import annotations

import csv
import importlib
import io
import json
import re
import shutil
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import pytest
from coperceive.budget_figure import (
    BudgetPlot,
    BudgetPoint,
    bytes_text,
    draw_budget,
    shown_name,
    x_axis,
)
from coperceive.cli import main
from coperceive.evaluation.budget import BudgetError, build_budget
from coperceive.evaluation.budget_report import (
    budget_plot,
    csv_text,
    document_text,
    latex_text,
    markdown_text,
    write_report,
)
from coperceive.evaluation.schemautil import validate_schema
from coperceive.model import BoxFrame
from coperceive.se3 import SE3
from matplotlib.figure import Figure
from matplotlib.text import Text

from tests.budget_fixture import (
    ALL,
    SINGLE,
    T0,
    T1,
    edit_run,
    evaluate,
    feature_run,
    provenance,
    write_boxes,
    write_scenes,
    write_set,
    write_sizes,
)
from tests.eval_fixture import set_record

SPEC = Path(__file__).parents[1] / "docs" / "spec"
SCHEMA: Any = json.loads((SPEC / "communication-budget.schema.json").read_text(encoding="utf-8"))
RUNS = ["mid-32", "mid-8", "mid-2", "other-8", "late", "early", "alone"]
SAID = {"late": "boxes", "early": "raw_points"}
# run: (found of 6, total bytes in 3 frames, median, maximum). Frame totals, in the order
# one@0, one@100000, two@0: features size x (2, 1, 0) senders; boxes 46 x (3, 1, 0); raw
# points 16 x (3 + 2, 5, 0).
EXPECTED: dict[str, tuple[int, int, float, int]] = {
    "mid-32": (6, 1200, 400.0, 800),
    "mid-8": (5, 300, 100.0, 200),
    "mid-2": (3, 75, 25.0, 50),
    "other-8": (4, 3000, 1000.0, 2000),
    "late": (4, 184, 46.0, 138),
    "early": (5, 160, 80.0, 80),
    "alone": (2, 0, 0.0, 0),
}


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("budget") / "scenes"
    write_set(root)
    return root


@pytest.fixture
def root(template: Path, tmp_path: Path) -> Path:
    """The scenes and evaluated runs of the fixture, for one test to change."""
    copy = tmp_path / "scenes"
    shutil.copytree(template, copy)
    return copy


@pytest.fixture
def drawn(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    figures: list[Any] = []
    save: Callable[..., Any] = vars(Figure)["savefig"]

    def keep(figure: Figure, *args: Any, **options: Any) -> Any:
        if figure not in figures:
            figures.append(figure)
        return save(figure, *args, **options)

    monkeypatch.setattr(Figure, "savefig", keep)
    return figures


def _build(root: Path, runs: list[str], said: dict[str, str] | None = None, **more: Any) -> Any:
    kinds = {k: v for k, v in SAID.items() if k in runs} if said is None else said
    return build_budget(root, root / "predictions", runs, payloads=kinds, **more)


def _run(document: Any, run_id: str) -> Any:
    return next(item for item in document["runs"] if item["run_id"] == run_id)


def _refused(root: Path, runs: list[str], said: dict[str, str] | None = None, **more: Any) -> str:
    with pytest.raises(BudgetError) as error:
        _build(root, runs, said, **more)
    return str(error.value)


# -- the numbers -----------------------------------------------------------------------------------


def test_hand_worked_example(template: Path) -> None:
    document = _build(template, RUNS)
    assert document["frames"] == 3
    assert document["scenes"] == [
        {"scene_id": "one", "receivers": ["ego"], "frames": 2},
        {"scene_id": "two", "receivers": ["ego"], "frames": 1},
    ]
    for run_id, (found, total, median, maximum) in EXPECTED.items():
        run = _run(document, run_id)
        assert run["map"] == {"0.5": pytest.approx(found / 6), "0.7": pytest.approx(found / 6)}
        assert run["ground_truth"] == 6
        assert run["not_measured"] is None
        assert run["bytes_per_frame"] == {
            "mean": pytest.approx(total / 3),
            "median": median,
            "maximum": maximum,
            "total": total,
            "frames_without_sender": 3 if run_id == "alone" else 1,
        }
    payloads = {item["run_id"]: item["payload"] for item in document["runs"]}
    assert payloads["mid-8"] == {
        "kind": "features",
        "from": "run.json",
        "bits": 8,
        "layers": ["fused"],
        "senders": ["car-b", "rsu"],
    }
    kinds = {name: (item["kind"], item["from"]) for name, item in payloads.items()}
    assert kinds["late"] == ("boxes", "option")
    assert kinds["early"] == ("raw_points", "option")
    assert kinds["alone"] == ("none", "run.json")
    assert payloads["late"]["bits"] is None and payloads["alone"]["senders"] == []


def test_only_recorded_agents_are_counted(root: Path) -> None:
    before = _build(root, ["late", "mid-8"])
    assert "every other agent of the scene with a pose at the frame" in before["notes"][0]
    edit_run(root, "late", agents=["car-b", "ego"])
    document = _build(root, ["late", "mid-8"])
    late = _run(document, "late")
    assert late["bytes_per_frame"]["total"] == 46 * (2 + 1)
    assert late["payload"]["senders"] == ["car-b"]
    assert "every other agent that its run.json lists with a pose" in document["notes"][0]


def test_schema(template: Path) -> None:
    document = json.loads(document_text(_build(template, RUNS)))
    validate_schema(document, SCHEMA)
    validator = cast(Any, importlib.import_module("jsonschema")).Draft202012Validator(SCHEMA)
    assert [error.message for error in validator.iter_errors(document)] == []
    assert set(document) == set(SCHEMA["required"])
    broken = {**document, "surprise": 1}
    assert list(validator.iter_errors(broken))


def test_keys_of_map_and_plot_threshold(root: Path, tmp_path: Path) -> None:
    config = tmp_path / "centre.yaml"
    config.write_text(
        "criterion: centre\nthresholds: [2.0, 1.0]\ndisplay_threshold: 2.0\n", encoding="utf-8"
    )
    for run_id in ("mid-8", "mid-2"):
        evaluate(root, run_id, "--config", str(config))
    document = json.loads(document_text(_build(root, ["mid-8", "mid-2"])))
    assert document["evaluation"]["plot_threshold"] == 2.0
    assert list(document["runs"][0]["map"]) == ["2.0", "1.0"]
    validator = cast(Any, importlib.import_module("jsonschema")).Draft202012Validator(SCHEMA)
    assert list(validator.iter_errors(document)) == []


def test_the_spec_lists_the_csv_columns(template: Path) -> None:
    text = (SPEC / "communication-budget.md").read_text(encoding="utf-8")
    listed = re.search(r"\*\*CSV columns\*\*, in this order: (.*?)\. The file is", text)
    assert listed is not None
    names = re.findall(r"`([^`]+)`", re.sub(r"\([^)]*\)", "", listed.group(1)))
    at = names.index("mAP@<threshold>")
    names[at : at + 1] = ["mAP@0.5", "mAP@0.7"]
    rows = list(csv.DictReader(io.StringIO(csv_text(_build(template, RUNS)))))
    assert list(rows[0]) == names
    # The number is the place by mean bytes, then by id.
    order = ["alone", "mid-2", "early", "late", "mid-8", "mid-32", "other-8"]
    assert [row["run"] for row in rows] == order


def test_same_bytes_in_any_order(template: Path, tmp_path: Path) -> None:
    folders = [tmp_path / "x", tmp_path / "y"]
    for folder, runs in zip(folders, (RUNS, RUNS[::-1]), strict=True):
        written, why = write_report(_build(template, runs), folder)
        assert why is None
        names = [path.name for path in written]
        assert names == [
            f"communication-budget{s}"
            for s in (".json", ".csv", ".md", ".tex", ".pdf", ".svg", ".png")
        ]
        assert sorted(path.name for path in folder.iterdir()) == sorted(names)
    for path in folders[0].iterdir():
        assert path.read_bytes() == (folders[1] / path.name).read_bytes(), path.name


# -- which payload a run is counted with -----------------------------------------------------------


def test_the_payload_is_never_guessed(template: Path) -> None:
    said = _refused(template, ["late", "mid-8"], {})
    assert "run.json of run 'late' does not say what its agents sent" in said
    assert "--payload late=KIND" in said


@pytest.mark.parametrize(
    ("said", "words"),
    [
        ({"mid-8": "boxes"}, "contradicts the run: its run.json records transmitted features"),
        ({"alone": "boxes"}, "contradicts the run: its run.json records that one agent ran alone"),
        ({"mid-8": "guess"}, "the payload must be features"),
        ({"absent": "boxes"}, "names run 'absent', which is not one of the runs"),
        ({"early": "none"}, "the result of the run is a fused output"),
    ],
)
def test_payload_refusals(template: Path, said: dict[str, str], words: str) -> None:
    assert words in _refused(template, ["mid-8", "alone", "early"], {"early": "boxes", **said})


def test_none_against_several_recorded_agents(root: Path) -> None:
    edit_run(root, "early", agents=["car-b", "ego"])
    assert "run.json lists 2 agents" in _refused(root, ["early", "mid-8"], {"early": "none"})


def test_features_that_were_not_measured(root: Path) -> None:
    document = _build(root, ["early", "mid-8"], {"early": "features"})
    run = _run(document, "early")
    assert run["bytes_per_frame"] is None and run["payload"]["bits"] is None
    assert "--option transmit_bits=32" in run["not_measured"]
    assert run["map"]["0.5"] == pytest.approx(5 / 6)
    assert document["caption"].endswith("Without a point: early.")
    row = list(csv.DictReader(io.StringIO(csv_text(document))))[-1]
    assert row["run"] == "early" and row["bytes_per_frame_mean"] == row["total_bytes"] == ""
    assert row["not_measured"] == run["not_measured"]
    plot = budget_plot(document)
    assert plot is not None and [point.run_id for point in plot.points] == ["mid-8"]


# -- transmitted sizes -----------------------------------------------------------------------------


def test_mixed_widths(root: Path) -> None:
    write_sizes(root, "mid-8", 100, {"one": 8, "two": 4})
    said = _refused(root, ["mid-8", "mid-2"])
    assert "run 'mid-8' mixes bit widths (8 in one, 4 in two)" in said
    assert "--force" in said


def test_sizes_for_some_scenes_only(root: Path) -> None:
    write_sizes(root, "mid-8", 100, {"one": 8})
    said = _refused(root, ["mid-8", "mid-2"])
    assert "transmitted sizes for 1 of its 2 evaluated scenes (none for two)" in said


def test_different_layers(root: Path) -> None:
    run_dir = root / "predictions" / "mid-8"
    listed = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    one = listed["provenance"]["transmitted_features"]["scenes"]["one"]
    write_sizes(root, "mid-8", 100, {"two": 8}, layers=("other",))
    mixed = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    block = mixed["provenance"]["transmitted_features"]
    block["scenes"]["one"] = one
    edit_run(root, "mid-8", transmitted_features=block)
    assert "different layers in one and two" in _refused(root, ["mid-8", "mid-2"])


def test_missing_changed_and_linked_sizes(root: Path) -> None:
    path = root / "predictions" / "mid-8" / "one" / "transmitted.json"
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("100", "101", 1), encoding="utf-8")
    assert "is not the file run.json lists" in _refused(root, ["mid-8", "mid-2"])
    path.write_text("{}", encoding="utf-8")
    assert "transmitted sizes of run 'mid-8'" in _refused(root, ["mid-8", "mid-2"])
    path.unlink()
    assert "one/transmitted.json is missing" in _refused(root, ["mid-8", "mid-2"])
    elsewhere = root.parent / "sizes.json"
    elsewhere.write_text(text, encoding="utf-8")
    path.symlink_to(elsewhere)
    assert "is a link, which is not followed" in _refused(root, ["mid-8", "mid-2"])


def test_a_sizes_file_over_the_limit(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("coperceive.models.transmitted.MAX_SIZES_BYTES", 10)
    assert "is larger than 10 bytes" in _refused(root, ["mid-8", "mid-2"])


def test_sizes_that_miss_a_scored_frame(root: Path) -> None:
    write_scenes(root, ("two",), poses={"ego": (T0, T1), "car-b": (T1,)})
    for run_id in ("mid-8", "late"):
        evaluate(root, run_id)
    run = _run(_build(root, ["mid-8", "late"]), "mid-8")
    assert run["bytes_per_frame"] is None and run["payload"]["bits"] == 8
    assert run["not_measured"].startswith("1 of 4 scored frames have no transmitted sizes")


# -- boxes and raw points --------------------------------------------------------------------------


def test_an_agent_without_single_boxes_is_not_zero(root: Path) -> None:
    single = {key: boxes for key, boxes in SINGLE.items() if key[1] != "rsu"}
    write_boxes(root, "late", ALL, single=single, recorded=provenance("c"))
    evaluate(root, "late")
    run = _run(_build(root, ["late", "mid-8"]), "late")
    assert run["bytes_per_frame"] is None
    assert "agent rsu in one: Run late has no single boxes" in run["not_measured"]


def test_a_missing_sweep_is_not_zero(root: Path) -> None:
    (root / "one" / "point_index.parquet").unlink()
    run = _run(_build(root, ["early", "mid-8"]), "early")
    assert run["bytes_per_frame"] is None
    assert "This scene has no point index" in run["not_measured"]


def test_faults_are_labelled_and_their_files_not_measured(root: Path) -> None:
    spec = {"seed": 1}
    for run_id in ("late", "mid-8"):
        edit_run(root, run_id, perturbation=spec)
    document = _build(root, ["late", "mid-8", "mid-2"])
    assert "Run with a fault spec: late, mid-8." in document["caption"]
    assert "not from what the faults left" in _run(document, "late")["not_measured"]
    assert _run(document, "mid-8")["bytes_per_frame"]["total"] == 300
    assert document["lines"] == []  # a fault spec is another difference than the width
    assert "with a fault spec" in markdown_text(document)
    plot = budget_plot(document)
    assert plot is not None and [point.faulted for point in plot.points] == [False, True]


def test_noise_that_the_plugin_added_is_labelled(root: Path) -> None:
    edit_run(root, "late", eval_noise="pose_2m")
    edit_run(root, "mid-8", eval_noise="none")
    edit_run(root, "mid-2", eval_noise="coperceive-fault-spec", perturbation={"seed": 1})
    document = _build(root, ["late", "mid-8", "mid-2"])
    noise = {run["run_id"]: run["input_noise"] for run in document["runs"]}
    assert noise == {"late": "pose_2m", "mid-8": None, "mid-2": None}
    assert any("run 'late' added noise to its own inputs" in note for note in document["notes"])
    assert "Run whose plugin added noise to its inputs: late (pose_2m)." in document["caption"]
    assert "with input noise pose\\_2m" in markdown_text(document)
    assert "with input noise pose\\_2m" in latex_text(document)
    plot = budget_plot(document)
    assert plot is not None
    assert [point.key for point in plot.points if point.run_id == "late"] == [
        "late (boxes, with input noise pose_2m)"
    ]


def test_a_fault_spec_beside_run_json(root: Path) -> None:
    (root / "predictions" / "mid-8" / "perturbation.json").write_text("{}\n", encoding="utf-8")
    document = _build(root, ["mid-8", "mid-2"])
    assert _run(document, "mid-8")["faulted"] is True
    assert document["lines"] == []  # run.json alone would call the two equal


# -- runs that cannot be compared ------------------------------------------------------------------


def test_the_number_of_runs(template: Path) -> None:
    assert "takes 2 to 32 runs" in _refused(template, ["mid-8"])
    assert "a run is named twice" in _refused(template, ["mid-8", "mid-8"])


def test_not_evaluated(root: Path) -> None:
    write_boxes(root, "raw", ALL, recorded=provenance())
    said = _refused(root, ["mid-8", "raw"], {"raw": "boxes"})
    assert "run 'raw' has no evaluated scene" in said and "coperceive eval run raw" in said


def test_an_evaluation_older_than_its_boxes(root: Path) -> None:
    write_boxes(root, "late", ALL[2:], single=SINGLE, recorded=provenance("c"), score=0.8)
    said = _refused(root, ["late", "mid-8"])
    assert "the evaluation of run 'late' is older than its boxes" in said
    assert "run `coperceive eval run late` again" in said


def test_a_body_box_that_moved_or_a_box_that_turned(root: Path) -> None:
    quarter = SE3.from_rpy_deg(0.0, 0.0, 90.0)
    write_scenes(root, pose=SE3(quarter.qw, 0.0, 0.0, quarter.qz, 3.0, 1.0, 0.0))
    moved = (*ALL[:-1], ("two", T0, (10.5, 0.0)))
    changes: list[tuple[BoxFrame, Any, dict[str, Any]]] = [
        (BoxFrame.BODY, moved, {}),
        (BoxFrame.WORLD, ALL, {"yaw_deg": 1.0}),
    ]
    evaluate(root, "mid-8")
    for frame, found, turned in changes:
        same: dict[str, Any] = {"single": SINGLE, "recorded": provenance("c"), "frame": frame}
        write_boxes(root, "late", ALL, **same)
        evaluate(root, "late")
        assert _run(_build(root, ["late", "mid-8"]), "late")["bytes_per_frame"]["total"] == 184
        write_boxes(root, "late", found, **same, **turned)
        said = _refused(root, ["late", "mid-8"])
        assert "the evaluation of run 'late' is older than its boxes" in said


@pytest.mark.parametrize("run_id", ["late", "early"])
@pytest.mark.parametrize(
    ("poses", "words"),
    [
        ({"ego": (T1,), "car-b": (T0, T1), "rsu": (T0,)}, "ego has no pose at 0 us"),
        ({"ego": (T0, T1, 200_000), "car-b": (T0, T1), "rsu": (T0,)}, "ego has a new pose at 200"),
        # car-b's own box went with its pose.
        ({"ego": (T0, T1), "car-b": (T1,), "rsu": (T0,)}, "ground truth of ego at 0 us is not"),
    ],
)
def test_a_scene_prepared_again_is_not_counted_as_zero(
    root: Path, run_id: str, poses: dict[str, tuple[int, ...]], words: str
) -> None:
    write_scenes(root, ("one",), poses=poses)
    said = _refused(root, [run_id, "mid-8"])
    assert f"scene 'one' is not the one that run '{run_id}' was evaluated on" in said
    assert words in said and f"run `coperceive eval run {run_id}` again" in said


def test_a_sender_that_the_scene_lost(root: Path) -> None:
    write_scenes(root, ("one",), poses={"ego": (T0, T1), "car-b": (T0, T1), "rsu": ()})
    # A single box of rsu says so in one run, the transmitted sizes in the other.
    assert "rsu has no pose at 0 us" in _refused(root, ["late", "early"])
    said = _refused(root, ["early", "mid-8"])
    assert "run 'mid-8'" in said and "rsu sent features at 0 us and has no pose there" in said


def test_rules_of_eval_compare(root: Path, tmp_path: Path) -> None:
    config = tmp_path / "config.yaml"
    config.write_text("thresholds: [0.5]\n", encoding="utf-8")
    evaluate(root, "mid-8", "--config", str(config))
    assert "thresholds [0.5] differ from 'mid-2' [0.5, 0.7]" in _refused(root, ["mid-8", "mid-2"])
    evaluate(root, "mid-8", "--protocol", "legacy")
    assert "were evaluated under different protocols" in _refused(root, ["mid-8", "mid-2"])
    config.write_text("score_threshold: 0.2\n", encoding="utf-8")
    evaluate(root, "mid-8", "--config", str(config))
    document = _build(root, ["mid-8", "mid-2"])
    assert "score_threshold: 0.3 vs 0.2" in document["notes"][0]
    assert document["lines"] == []
    assert document["evaluation"]["same_config"] is False
    differs = "The runs were not all scored with the same config"
    assert differs in document["caption"] and differs in latex_text(document)
    plot = budget_plot(document)
    assert plot is not None and differs in plot.note
    evaluate(root, "mid-8", "--preset", "coperceive-default-v1")
    document = _build(root, ["mid-8", "mid-2"])
    assert [item["difference"] for item in document["warnings"]] == ["missing"]
    assert "do not both record an evaluation preset" in markdown_text(document)
    plot = budget_plot(document)
    assert plot is not None and "not all scored under one evaluation preset" in plot.note
    validate_schema(json.loads(document_text(document)), SCHEMA)


def test_a_scene_prepared_again_between_two_scorings_is_a_warning(root: Path) -> None:
    """Other intensities move no box, so the samples and the ground truth are the same."""
    write_scenes(root, ("one",), intensity=0.5)
    evaluate(root, "mid-8")
    document = _build(root, ["mid-8", "mid-2"])
    (warning,) = document["warnings"]
    assert (warning["kind"], warning["difference"]) == ("scene_preparation_differs", "scored_on")
    assert warning["runs"] == ["mid-2", "mid-8"]
    said = "were scored on different preparations of scene 'one'"
    assert said in warning["message"] and said in markdown_text(document)
    plot = budget_plot(document)
    assert plot is not None
    for text in (document["caption"], latex_text(document), plot.note):
        assert "Some scenes were prepared again between the runs" in text
        assert "evaluation preset" not in text
    validate_schema(json.loads(document_text(document)), SCHEMA)
    evaluate(root, "mid-2")
    assert _build(root, ["mid-8", "mid-2"])["warnings"] == []


def test_one_threshold_of_two_criteria(root: Path, tmp_path: Path) -> None:
    config = tmp_path / "config.yaml"
    for run_id, criterion in (("mid-8", "centre"), ("mid-2", "iou_bev")):
        text = f"criterion: {criterion}\nthresholds: [0.5]\ndisplay_threshold: 0.5\n"
        config.write_text(text, encoding="utf-8")
        evaluate(root, run_id, "--config", str(config))
    said = _refused(root, ["mid-8", "mid-2"])
    assert "were matched by different criteria (iou_bev vs centre)" in said
    assert "run `coperceive eval run` again with one config" in said


def test_different_classes(root: Path) -> None:
    write_boxes(root, "late", ALL, single=SINGLE, recorded=provenance(), categories=("bus", "car"))
    evaluate(root, "late")
    assert "have different box classes (bus, car vs car)" in _refused(root, ["late", "mid-8"])


def test_different_scenes_and_receivers(root: Path) -> None:
    shutil.rmtree(root / "predictions" / "mid-8" / "two")
    said = _refused(root, ["mid-8", "mid-2"])
    assert "not evaluated on the same scenes (only one of them has two)" in said
    # car-b has no pose in the frame of ego in scene two, so that box has to go.
    write_boxes(root, "early", ALL[:-1], recorded=provenance("d"), receiver="car-b")
    evaluate(root, "early")
    said = _refused(root, ["early", "mid-2"])
    assert "not evaluated for the same receiving agents" in said and "one/car-b" in said


def test_different_frames(root: Path) -> None:
    write_scenes(root, ("two",), poses={"ego": (T0, T1), "car-b": (T1,)})
    evaluate(root, "late")
    said = _refused(root, ["late", "mid-2"])
    assert "scene 'two' is not the one that run 'mid-2' was evaluated on" in said
    assert f"ego has a new pose at {T1} us" in said


def test_different_ground_truth(root: Path) -> None:
    write_scenes(root, ("one",), shift=0.1)
    evaluate(root, "late")
    said = _refused(root, ["late", "mid-8"])
    assert "run 'mid-8' was evaluated on" in said
    assert "the ground truth of ego at 0 us is not the same" in said
    # Other points: D holds none now, so it is no ground truth for a run evaluated after that.
    write_scenes(root, ("one",), points_at=(60.0, 60.0))
    evaluate(root, "late")
    said = _refused(root, ["late", "mid-8"])
    assert "were scored against different ground truth" in said
    assert "again for both on the same prepared scenes" in said


def test_own_boxes_need_the_ego_only_ground_truth(root: Path, tmp_path: Path) -> None:
    own = {key: boxes for key, boxes in SINGLE.items() if key[1] == "ego"}
    write_boxes(root, "own", (), single=own, fused=False, recorded=provenance("f"))
    evaluate(root, "own")
    said = _refused(root, ["own", "mid-8"], {"own": "none"})
    assert "gt_scope: ego_only" in said
    config = tmp_path / "ego.yaml"
    config.write_text("gt_scope: ego_only\n", encoding="utf-8")
    for run_id in ("own", "mid-8"):
        evaluate(root, run_id, "--config", str(config))
    document = _build(root, ["own", "mid-8"], {"own": "none"})
    run = _run(document, "own")
    assert run["scored_output"] == "single" and run["ground_truth"] == 5
    assert run["map"]["0.5"] == pytest.approx(4 / 5)
    assert run["bytes_per_frame"]["total"] == 0
    assert "has no evaluated fused output" in _refused(root, ["own", "mid-8"], {"own": "boxes"})


def test_a_run_that_found_nothing_is_a_point_at_zero(root: Path) -> None:
    """Its files record whose boxes are missing; without that it had no fused output."""
    write_boxes(root, "early", (), recorded=provenance("d"))
    for scene_id in ("one", "two"):
        set_record(root / "predictions", "early", scene_id, {"outputs": [["ego", "fused"]]})
    evaluate(root, "early")
    document = _build(root, ["early", "mid-8"])
    assert _run(document, "early")["map"]["0.5"] == 0.0
    assert _run(document, "early")["ground_truth"] == _run(document, "mid-8")["ground_truth"] > 0


def test_threshold(template: Path) -> None:
    document = _build(template, RUNS, threshold=0.7)
    assert document["evaluation"]["plot_threshold"] == 0.7
    assert "--threshold 0.6 is not one the runs" in _refused(template, RUNS, threshold=0.6)


# -- lines and the plot ----------------------------------------------------------------------------


def test_only_widths_of_one_checkpoint_are_joined(template: Path) -> None:
    assert _build(template, RUNS)["lines"] == [["mid-2", "mid-8", "mid-32"]]
    assert _build(template, ["mid-8", "other-8"])["lines"] == []


def test_another_difference_is_not_joined(root: Path) -> None:
    feature_run(root, "again-8", 100, 8, 5)
    document = _build(root, ["mid-8", "mid-2", "again-8"])
    assert document["lines"] == []
    assert any("repeat a bit width" in note for note in document["notes"])
    changed = provenance("a", 4)["options"]
    feature_run(root, "mid-4", 50, 4, 4, options={**changed, "score_threshold": 0.2})
    assert _build(root, ["mid-8", "mid-4"])["lines"] == []


def test_other_model_code_is_not_joined(root: Path) -> None:
    for run_id, gpu in (("mid-8", "one"), ("mid-2", "another")):
        edit_run(root, run_id, environment={"opencood": "0.1", "gpu": gpu})
    assert _build(root, ["mid-8", "mid-2"])["lines"] == [["mid-2", "mid-8"]]
    edit_run(root, "mid-8", git_commit="1" * 40)
    assert _build(root, ["mid-8", "mid-2"])["lines"] == []
    edit_run(root, "mid-8", git_commit=None, environment={"opencood": "0.2"})
    assert _build(root, ["mid-8", "mid-2"])["lines"] == []
    edit_run(root, "mid-8", environment={"opencood": "0.1"}, dependencies={"other": {"a": "b"}})
    assert _build(root, ["mid-8", "mid-2"])["lines"] == []


def test_the_checkpoint_counts_by_its_hash(root: Path) -> None:
    recorded = provenance("a", 4)
    recorded["options"]["checkpoint"] = recorded["checkpoint"]["path"] = "/scratch/77/a.zip"
    feature_run(root, "mid-4", 50, 4, 4)
    edit_run(root, "mid-4", **recorded)
    assert _build(root, ["mid-8", "mid-4"])["lines"] == [["mid-4", "mid-8"]]


def test_the_figure(template: Path, tmp_path: Path, drawn: list[Any]) -> None:
    write_report(_build(template, RUNS), tmp_path / "out")
    (figure,) = drawn
    (axes,) = figure.axes
    assert axes.get_xscale() == "log"
    assert "log scale" in axes.get_xlabel() and "0 bytes were sent" in axes.get_xlabel()
    assert axes.get_ylabel() == "mAP@0.5 (BEV)"
    joined = [line for line in axes.lines if len(line.get_xdata()) == 3]
    assert [list(line.get_xdata()) for line in joined] == [[25.0, 100.0, 400.0]]
    divider = next(line for line in axes.lines if len(line.get_xdata()) == 2)
    zero = min(line.get_xdata()[0] for line in axes.lines if len(line.get_xdata()) == 1)
    assert zero < divider.get_xdata()[0] < 10
    assert axes.get_xticklabels()[0].get_text() == "0 B"
    labels = [text.get_text() for text in axes.texts]
    assert labels == ["1", "2 (2 bit)", "3", "4", "5 (8 bit)", "6 (32 bit)", "7 (8 bit)"]
    key = [text.get_text() for text in figure.legends[0].get_texts()]
    assert key[0] == "1  alone (nothing)" and key[1] == "2  mid-2 (features, 2 bit)"
    assert key[2] == "3  early (raw points)" and key[3] == "4  late (boxes)"
    title = figure.legends[0].get_title().get_text().replace("\n", " ")
    assert "Different checkpoints are different training runs" in title
    boxes = [text.get_window_extent() for text in axes.texts]
    for index, box in enumerate(boxes):
        assert not any(box.overlaps(other) for other in boxes[index + 1 :])


def test_no_label_is_on_a_line() -> None:
    """A line that climbs steeply from a point leaves through the place above it, where the
    label would go first. The labels are checked as drawn, along every line."""
    found = {2: (20e3, 0.60), 4: (40e3, 0.76), 8: (80e3, 0.80), 32: (320e3, 0.801)}
    curve = [
        BudgetPoint(f"w{bits}", number, "features", bits, sent, ap, "a", False, f"w{bits}")
        for number, (bits, (sent, ap)) in enumerate(found.items(), start=1)
    ]
    single = BudgetPoint("alone", 5, "none", None, 0.0, 0.55, "b", False, "alone")
    figure = Figure()
    axes: Any = figure.subplots()
    lines = (tuple(point.run_id for point in curve),)
    draw_budget(figure, axes, BudgetPlot((*curve, single), lines, "AP", "note"))
    assert axes.get_xscale() == "log"
    divider, joined = sorted(axes.lines, key=lambda line: len(line.get_xdata()))[-2:]
    assert (len(divider.get_xdata()), len(joined.get_xdata())) == (2, 4)
    figure.draw_without_rendering()  # a label has its place only once it is drawn
    labels = {text.get_text(): Text.get_window_extent(text) for text in axes.texts}
    assert len(labels) == 5
    assert all(axes.bbox.fully_contains(box.x0, box.y0) for box in labels.values())
    assert all(axes.bbox.fully_contains(box.x1, box.y1) for box in labels.values())
    for line in (divider, joined):
        corners = line.get_transform().transform(line.get_path().vertices)
        for (x0, y0), (x1, y1) in zip(corners, corners[1:], strict=False):
            for part in range(501):
                x, y = x0 + (x1 - x0) * part / 500, y0 + (y1 - y0) * part / 500
                on = [name for name, box in labels.items() if box.contains(x, y)]
                assert not on, f"{on} is on a line at {x:.0f}, {y:.0f}"


def test_the_x_axis() -> None:
    assert not x_axis([100.0, 900.0]).log
    assert not x_axis([0.0, 900.0]).log and x_axis([0.0, 900.0]).zero is None
    assert not x_axis([0.0]).log
    log = x_axis([20.0, 3000.0])
    assert log.log and log.zero is None
    assert [text for _place, text in log.ticks] == ["10 B", "100 B", "1 kB", "10 kB"]
    with_zero = x_axis([0.0, 20.0, 3000.0])
    assert with_zero.zero is not None and with_zero.divider is not None
    assert with_zero.limits[0] < with_zero.zero < with_zero.divider < 10
    assert with_zero.place(0.0) == with_zero.zero and with_zero.place(20.0) == 20.0
    assert bytes_text(435_000) == "435 kB" and bytes_text(5.8e7) == "58 MB"


def test_without_matplotlib(
    template: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    document = _build(template, RUNS)
    write_report(document, tmp_path)
    monkeypatch.setitem(sys.modules, "matplotlib", None)
    written, why = write_report(document, tmp_path)
    assert why is not None and "coperceive[plot]" in why
    # The plot of the earlier report is not left beside the new table.
    assert sorted(path.suffix for path in tmp_path.iterdir()) == [".csv", ".json", ".md", ".tex"]
    assert len(written) == 4


# -- names are data --------------------------------------------------------------------------------


def test_hostile_names(root: Path, tmp_path: Path, drawn: list[Any]) -> None:
    name = "=1+1|$x_1$ [a]&<b>%#{}\u202e"
    shutil.copytree(root / "predictions" / "mid-8", root / "predictions" / name)
    path = root / "predictions" / name / "run.json"
    record = {**json.loads(path.read_text(encoding="utf-8")), "run_id": name, "model": "@evil\n"}
    path.write_text(json.dumps(record), encoding="utf-8")
    document = _build(root, [name, "late"], {"late": "boxes"})
    row = list(csv.DictReader(io.StringIO(csv_text(document))))[1]
    assert row["run"].startswith("'=1+1|$x_1$") and row["model"] == "'@evil\ufffd"
    markdown = markdown_text(document)
    assert r"=1+1\|\$x\_1\$ \[a\]\&\<b\>%\#{}" in markdown and "\u202e" not in markdown
    latex = latex_text(document)
    assert r"{=1+1\textbar{}\$x\_1\$ [a]\&\textless{}b\textgreater{}\%\#\{\}?}" in latex
    write_report(document, tmp_path / "out")
    key = [text.get_text() for text in drawn[0].legends[0].get_texts()]
    assert key[1].startswith(r"2  =1+1|\$x_1\$ [a]&<b>%#{}")
    assert len(shown_name("x" * 500)) <= 60


def test_the_latex_table_has_each_remark_once_below_it(root: Path) -> None:
    for run_id in ("raw-a", "raw-b"):
        write_boxes(root, run_id, ALL[:4], recorded=provenance("c"))
        evaluate(root, run_id)
    said = {"raw-a": "features", "raw-b": "features"}
    latex = latex_text(_build(root, ["mid-8", "raw-a", "raw-b"], said))
    table, below = latex.split("\\end{tabular}}")
    assert "not measured" not in table and "Remark" not in table
    assert len({line.count(" & ") for line in table.splitlines() if " & " in line}) == 1
    assert "{\\shortstack[r]{Mean bytes\\\\per frame}}" in table
    assert below.count("not measured") == 1 and "Runs 2, 3: not measured: " in below
    assert "-{}-option transmit\\_bits=32" in below and "--" not in below


def test_a_run_that_is_a_link_out_of_the_root(root: Path, capsys: Any) -> None:
    outside = root.parent / "outside"
    shutil.move(root / "predictions" / "mid-8", outside)
    (root / "predictions" / "mid-8").symlink_to(outside)
    with pytest.raises(SystemExit):
        main(["eval", "budget", "mid-8", "mid-2", "--root", str(root)])
    assert "leaves" in capsys.readouterr().err


# -- the command -----------------------------------------------------------------------------------


def test_command(template: Path, tmp_path: Path, capsys: Any) -> None:
    out = tmp_path / "report"
    said = ["--payload", "late=boxes", "--payload", "early=raw_points"]
    main(["eval", "budget", *RUNS, "--root", str(template), *said, "--out", str(out)])
    printed = capsys.readouterr()
    assert printed.out == (out / "communication-budget.md").read_text(encoding="utf-8")
    assert printed.err.count("wrote ") == 7
    row = "| 6 | mid-32 | features | 32 | 1.000 | 1.000 | 400.0 | 400.0 | 800.0 | 1 |"
    assert row in printed.out


@pytest.mark.parametrize(
    ("flags", "words"),
    [
        (["--payload", "late"], "is not of the form RUN=KIND"),
        (["--payload", "late=boxes", "--payload", "late=none"], "names run 'late' twice"),
        ([], "does not say what its agents sent"),
    ],
)
def test_command_errors(template: Path, flags: list[str], words: str, capsys: Any) -> None:
    with pytest.raises(SystemExit):
        main(["eval", "budget", "late", "mid-8", "--root", str(template), *flags])
    assert words in capsys.readouterr().err
