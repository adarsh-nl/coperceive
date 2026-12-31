# SPDX-License-Identifier: Apache-2.0
"""``coperceive model curve``: a training run's curve file as a thinned document or as text,
also while the training still writes the file. Every curve is written here; every value is
invented.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any, cast

import pytest
from coperceive.cli import main
from coperceive.models.curve import MAX_TERMS, CurvePoint
from coperceive.models.curve_view import MAX_POINTS, MIN_POINTS, curve_view, thin, view_lines
from coperceive.models.spec import TrainCurve, load_manifest

from tests.fake_trainer import MANIFEST as FAKE

HEADER = {
    "format": "coperceive-training-curve",
    "format_version": 1,
    "kind": "header",
    "plugin": "faketrain",
    "model": "default",
}


def _step(epoch: int, iteration: int, loss: float | None, of: int | None = 4) -> dict[str, Any]:
    point: dict[str, Any] = {"kind": "train", "epoch": epoch, "iteration": iteration}
    if of is not None:
        point["of"] = of
    return {**point, "elapsed_s": epoch * 10 + iteration, "values": {"aux_term": 1, "loss": loss}}


def _score(epoch: int, score: float | None) -> dict[str, Any]:
    return {"kind": "validation", "epoch": epoch, "elapsed_s": epoch, "values": {"score": score}}


def _write(out: Path, points: list[dict[str, Any]], tail: str = "", run_id: str = "r1") -> Path:
    run = out / run_id
    run.mkdir(parents=True, exist_ok=True)
    text = "".join(json.dumps(line) + "\n" for line in [HEADER, *points])
    (run / "curves.jsonl").write_text(text + tail, encoding="utf-8")
    return run


def _curve_spec() -> TrainCurve:
    train = load_manifest(FAKE).train
    assert train is not None
    return train.curve


def _argv(out: Path, *extra: str, run_id: str = "r1") -> list[str]:
    return ["model", "curve", f"--manifest={FAKE}", f"--out={out}", f"--run-id={run_id}", *extra]


def _document(capsys: pytest.CaptureFixture[str], argv: list[str]) -> dict[str, Any]:
    main([*argv, "--json"])
    return cast(dict[str, Any], json.loads(capsys.readouterr().out))


def test_the_document_holds_the_points_of_the_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    points = [_step(1, 1, 3.5), _step(1, 4, 2.5), _score(1, 0.5), _step(2, 2, None), _score(2, 0.9)]
    _write(tmp_path, points)
    document = _document(capsys, _argv(tmp_path))
    assert document["format"] == "coperceive-training-curve-view"
    assert (document["run_id"], document["plugin"], document["model"]) == (
        "r1",
        "faketrain",
        "default",
    )
    assert (document["value"], document["metric"], document["better"]) == (
        "loss",
        "score",
        "higher",
    )
    assert [point["position"] for point in document["train"]] == [0.25, 1.0, 1.5]
    assert [point["values"]["loss"] for point in document["train"]] == [3.5, 2.5, None]
    assert document["train"][0]["values"]["aux_term"] == 1
    assert [(p["epoch"], p["value"]) for p in document["validation"]] == [(1, 0.5), (2, 0.9)]
    assert (document["best_epoch"], document["skipped"], document["names_left_out"]) == (2, 0, 0)
    assert (document["train_not_finite"], document["validation_not_finite"]) == (1, 0)
    assert (document["train_points"], document["validation_points"]) == (3, 2)
    assert str(tmp_path) not in json.dumps(document)


def test_a_line_that_is_still_being_written_is_left_out_and_read_the_next_time(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    whole = json.dumps(_step(1, 2, 2.0))
    run = _write(tmp_path, [_step(1, 1, 3.0)], tail=whole[:25])
    first = _document(capsys, _argv(tmp_path))
    assert [point["iteration"] for point in first["train"]] == [1]
    assert first["skipped"] == 0
    with (run / "curves.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(whole[25:] + "\n")
    second = _document(capsys, _argv(tmp_path))
    assert [point["iteration"] for point in second["train"]] == [1, 2]


@pytest.mark.parametrize("text", [None, "", json.dumps(HEADER)[:30]])
def test_a_run_without_a_complete_first_line_has_no_curve_yet(
    text: str | None, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run = tmp_path / "r1"
    run.mkdir()
    if text is not None:
        (run / "curves.jsonl").write_text(text, encoding="utf-8")
    document = _document(capsys, _argv(tmp_path))
    assert (document["curve_file"], document["train"], document["validation"]) == (False, [], [])
    assert (document["value"], document["best_epoch"]) == (None, None)
    main(_argv(tmp_path))
    assert "no curve yet" in capsys.readouterr().out


def test_a_file_that_is_no_curve_file_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run = tmp_path / "r1"
    run.mkdir()
    for text in ("not a header\n", "x" * 70_000):
        (run / "curves.jsonl").write_text(text, encoding="utf-8")
        with pytest.raises(SystemExit):
            main(_argv(tmp_path, "--json"))
        assert "is not a training curve file" in capsys.readouterr().err


def _points(values: list[float | None]) -> list[CurvePoint]:
    return [
        CurvePoint("train", 1, index + 1, None, float(index), {"loss": value})
        for index, value in enumerate(values)
    ]


def _hidden_gaps(points: list[CurvePoint], kept: list[CurvePoint]) -> list[int]:
    """The steps whose loss is not finite and over which a line through ``kept`` is drawn."""
    shown = {point.iteration for point in kept}
    hidden: list[int] = []
    passed: list[int] = []  # since the last kept point
    drawn = False  # the last kept point has a finite loss
    for point in points:
        finite = point.values["loss"] is not None
        if point.iteration in shown:
            hidden += passed if drawn and finite else []
            passed, drawn = [], finite
        elif not finite:
            passed.append(point.iteration or 0)
    return hidden


@pytest.mark.parametrize("gaps", ["none", "a long one", "many short ones"])
def test_thinning_keeps_the_first_the_last_and_every_parts_lowest_and_highest(gaps: str) -> None:
    """Also the place of a value that is not finite: no line is drawn over one."""
    values: list[float | None] = [float((index * 7919) % 1000) for index in range(5000)]
    values[1234], values[4321] = -5.0, 5000.0  # one low and one high step in a long training
    if gaps == "a long one":
        values[2000:2300] = [None] * 300
    elif gaps == "many short ones":
        values[1::7] = [None] * len(values[1::7])  # neither of the two steps above
    points = _points(values)
    for limit in (10, 11, 100, 400):
        kept = thin(points, "loss", limit)
        assert len(kept) <= limit
        assert any(point.values["loss"] is None for point in kept) == (gaps != "none")
        assert _hidden_gaps(points, kept) == []
        assert (kept[0], kept[-1]) == (points[0], points[-1])
        assert points[1234] in kept and points[4321] in kept
        assert [point.iteration for point in kept] == sorted({p.iteration or 0 for p in kept})
        assert all(points[(point.iteration or 0) - 1] is point for point in kept)
    assert thin(points[:10], "loss", 10) == points[:10]


def test_only_the_values_the_charts_draw_are_counted_as_not_finite(tmp_path: Path) -> None:
    """A term that is null beside a finite loss leaves no gap in the chart, and a step without
    the drawn value is not one whose value is not finite."""
    steps = [_step(1, step, 1.0) for step in (1, 2, 3, 4)]
    steps[1]["values"]["aux_term"] = None
    steps[2]["values"]["loss"] = None
    del steps[3]["values"]["loss"]
    run = _write(tmp_path, [*steps, _score(1, None), _score(2, 0.5)])
    view = curve_view(run, "r1", "faketrain", _curve_spec())
    assert (view["train_not_finite"], view["validation_not_finite"]) == (1, 1)
    assert [line.split()[-1] for line in view_lines(view)[2:6]] == ["1", "1", "number", "none"]


def test_a_long_validation_curve_keeps_an_epoch_without_a_finite_value(tmp_path: Path) -> None:
    scores = [None if 500 <= epoch < 600 else epoch / 1000 for epoch in range(1, 1001)]
    run = _write(tmp_path, [_score(epoch + 1, score) for epoch, score in enumerate(scores)])
    view = curve_view(run, "r1", "faketrain", _curve_spec(), 20)
    shown = cast(list[dict[str, Any]], view["validation"])
    assert [point["epoch"] for point in shown if point["value"] is None] == [500]
    assert view["validation_not_finite"] == 100 and len(shown) <= 20


def test_a_damaged_line_costs_that_line_and_not_the_curve(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Counts of more digits than the log's reader takes, up to one no float can hold."""
    huge = int("1" + "0" * 400)
    lines = [_step(huge, 1, 1.0), _step(1, huge, 1.0), _step(2**64, 1, 1.0), _score(huge, 0.5)]
    damaged = [{**line, "elapsed_s": 1} for line in lines]  # only the counts are wrong
    _write(tmp_path, [_step(1, 1, 3.0), *damaged, _step(1, 2, 2.0, of=huge), _score(1, 0.5)])
    document = _document(capsys, _argv(tmp_path))
    assert [point["iteration"] for point in document["train"]] == [1, 2]
    assert (document["skipped"], document["validation_points"]) == (4, 1)


def test_a_file_with_thousands_of_value_names_shows_sixteen_of_them(tmp_path: Path) -> None:
    """The drawn value is among them, wherever the file names it."""
    step = _step(1, 1, 2.0)
    step["values"] = {**{f"term_{index}": 1.0 for index in range(5000)}, "loss": 2.0}
    view = curve_view(_write(tmp_path, [step]), "r1", "faketrain", _curve_spec())
    (shown,) = cast(list[dict[str, Any]], view["train"])
    assert len(shown["values"]) == MAX_TERMS and shown["values"]["loss"] == 2.0
    assert (view["value"], view["names_left_out"]) == ("loss", 5001 - MAX_TERMS)


@pytest.mark.parametrize(("better", "best"), [("higher", 778), ("lower", 41)])
def test_the_best_validation_point_stays_in_a_long_training(
    better: str, best: int, tmp_path: Path
) -> None:
    """Of equal best values the earliest epoch is the best one, as for the checkpoints."""
    scores = [0.5 + (epoch % 7) / 100 for epoch in range(1, 1001)]
    scores[777] = scores[900] = 0.99
    scores[40] = scores[60] = 0.01
    run = _write(tmp_path, [_score(epoch + 1, score) for epoch, score in enumerate(scores)])
    spec = dataclasses.replace(_curve_spec(), better=better)
    view = curve_view(run, "r1", "faketrain", spec, 20)
    shown = cast(list[dict[str, Any]], view["validation"])
    assert (view["best_epoch"], view["validation_points"]) == (best, 1000)
    assert len(shown) <= 20
    epochs = [point["epoch"] for point in shown]
    assert best in epochs and (epochs[0], epochs[-1]) == (1, 1000)


def test_an_epoch_without_a_stated_length_takes_the_longest_one_of_the_file(tmp_path: Path) -> None:
    points = [_step(1, step, 1.0, of=None) for step in (1, 2, 3, 4)] + [_step(2, 1, 1.0, of=None)]
    view = curve_view(_write(tmp_path, points), "r1", "faketrain", _curve_spec())
    shown = cast(list[dict[str, Any]], view["train"])
    assert [point["position"] for point in shown] == [0.25, 0.5, 0.75, 1.0, 1.25]


def test_the_text_output_lists_the_points_and_marks_the_best(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path, [_step(1, 1, 3.5), _step(1, 2, None), _score(1, 0.5), _score(2, 0.9)])
    main(_argv(tmp_path))
    lines = capsys.readouterr().out.splitlines()
    assert lines == [
        "run r1: 2 of 2 training points, 2 of 2 validation points",
        "epoch  step      training loss",
        "    1  1         3.5",
        "    1  2         not a finite number",
        "epoch  validation score (higher is better)",
        "    1  0.5",
        "    2  0.9  best",
    ]


def test_a_missing_run_and_a_number_of_points_out_of_range_are_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit):
        main(_argv(tmp_path, run_id="r9"))
    assert "is not a folder, so it holds no training run" in capsys.readouterr().err
    _write(tmp_path, [_step(1, 1, 1.0)])
    for points in (MIN_POINTS - 1, MAX_POINTS + 1):
        with pytest.raises(SystemExit):
            main(_argv(tmp_path, f"--points={points}"))
        assert "--points must be from 10 to 5000" in capsys.readouterr().err


def test_a_plugin_that_does_not_train_says_so(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    manifest = tmp_path / "model.yaml"
    text = FAKE.read_text(encoding="utf-8")
    manifest.write_text(text[: text.index("\ntrain:\n") + 1], encoding="utf-8")
    argv = ["model", "curve", f"--manifest={manifest}", f"--out={tmp_path}", "--run-id=r1"]
    with pytest.raises(SystemExit):
        main(argv)
    assert "does not declare training" in capsys.readouterr().err
