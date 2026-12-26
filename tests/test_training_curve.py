# SPDX-License-Identifier: Apache-2.0
"""The training curve file: the follower, the reader, the checkpoint list and the best
checkpoint (docs/spec/training-curve.md). Every log line here is synthetic."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from coperceive.models.curve import (
    CURVE_FORMAT,
    MAX_LINE_BYTES,
    Checkpoint,
    CurveError,
    CurveFollower,
    CurvePoint,
    LineParser,
    best_checkpoint,
    list_checkpoints,
    read_curve,
)
from coperceive.models.spec import TrainCurve, load_manifest

from tests.fake_trainer import MANIFEST as FAKE
from tests.opencood_plugin import MANIFEST as OPENCOOD

HEADER = {"plugin": "faketrain", "model": "default", "run_id": "t1"}


def _spec() -> TrainCurve:
    train = load_manifest(FAKE).train
    assert train is not None
    return train.curve


class _Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        self.now += 0.5
        return self.now


def _follower(tmp_path: Path, **kwargs: int) -> CurveFollower:
    return CurveFollower(
        tmp_path / "train.log",
        tmp_path / "curves.jsonl",
        _spec(),
        header=HEADER,
        clock=_Clock(),
        **kwargs,
    )


def _append(tmp_path: Path, text: str) -> None:
    with (tmp_path / "train.log").open("ab") as handle:
        handle.write(text.encode("utf-8"))


def _lines(tmp_path: Path) -> list[dict[str, object]]:
    text = (tmp_path / "curves.jsonl").read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines()]


def _keys(tmp_path: Path) -> list[tuple[object, object, object]]:
    return [(p.kind, p.epoch, p.iteration) for p in read_curve(tmp_path / "curves.jsonl").points]


def test_the_header_names_the_format_and_carries_no_path_host_or_user(tmp_path: Path) -> None:
    _follower(tmp_path)
    (header,) = _lines(tmp_path)
    assert header["format"] == CURVE_FORMAT and header["format_version"] == 1
    assert header["kind"] == "header"
    assert set(header) == {
        "format",
        "format_version",
        "kind",
        "plugin",
        "model",
        "run_id",
        "created_utc",
    }
    assert str(tmp_path) not in json.dumps(header)


def test_points_follow_the_log_with_named_terms_and_elapsed_time(tmp_path: Path) -> None:
    follower = _follower(tmp_path)
    assert follower.poll() == 0  # no log yet
    _append(tmp_path, "banner line\nstep epoch=1 it=1/2 loss=0.5 aux_term=0.25\n")
    _append(tmp_path, "step epoch=1 it=2/2 loss=0.4 aux_term=nan\nvalidated epoch=1 score=0.7\n")
    assert follower.poll() == 3
    first, second, validation = _lines(tmp_path)[1:]
    assert first == {
        "kind": "train",
        "epoch": 1,
        "iteration": 1,
        "of": 2,
        "elapsed_s": first["elapsed_s"],
        "values": {"loss": 0.5, "aux_term": 0.25},
    }
    assert second["values"] == {"loss": 0.4, "aux_term": None}  # not finite: null, not NaN
    assert validation["kind"] == "validation" and validation["values"] == {"score": 0.7}
    assert "iteration" not in validation
    elapsed = [point.elapsed_s for point in read_curve(tmp_path / "curves.jsonl").points]
    assert elapsed == sorted(elapsed) and elapsed[0] > 0
    assert follower.poll() == 0  # nothing new: nothing written twice


def test_a_line_cut_in_the_middle_waits_for_its_end(tmp_path: Path) -> None:
    follower = _follower(tmp_path)
    _append(tmp_path, "step epoch=1 it=1/2 loss=0.5\nstep epoch=1 it=2/2 loss=0.4")
    assert follower.poll() == 1
    assert _keys(tmp_path) == [("train", 1, 1)]
    # The cut line is never parsed as it stands: its value could be half a number.
    _append(tmp_path, "25\n")
    assert follower.poll() == 1
    assert read_curve(tmp_path / "curves.jsonl").points[-1].values == {"loss": 0.425}


def test_carriage_returns_end_a_line_as_progress_bars_write_them(tmp_path: Path) -> None:
    follower = _follower(tmp_path)
    _append(tmp_path, "step epoch=1 it=1/3 loss=0.5\rstep epoch=1 it=2/3 loss=0.4\r")
    _append(tmp_path, "step epoch=1 it=2/3 loss=0.4\rstep epoch=1 it=3/3 loss=0.3")
    assert follower.poll() == 2  # the repeated line is one point; the last has no end yet
    assert _keys(tmp_path) == [("train", 1, 1), ("train", 1, 2)]


def test_a_very_long_line_is_skipped_and_the_next_line_still_counts(tmp_path: Path) -> None:
    follower = _follower(tmp_path)
    _append(tmp_path, "step epoch=1 it=1/9 loss=0.5\n")
    _append(tmp_path, "step epoch=1 it=2/9 loss=0.4 " + "x" * (MAX_LINE_BYTES + 10))
    assert follower.poll() == 1
    _append(tmp_path, "y" * 3_000_000)  # still the same line, over several reads
    assert follower.poll() == 0
    _append(tmp_path, " loss=9\nstep epoch=1 it=3/9 loss=0.3\n")
    assert follower.poll() == 1
    assert _keys(tmp_path) == [("train", 1, 1), ("train", 1, 3)]


def test_a_truncated_or_replaced_log_is_read_again_without_repeating(tmp_path: Path) -> None:
    follower = _follower(tmp_path)
    _append(tmp_path, "step epoch=1 it=1/2 loss=0.5\nstep epoch=1 it=2/2 loss=0.4\n")
    assert follower.poll() == 2
    # Truncated: shorter than what was read.
    (tmp_path / "train.log").write_text("step epoch=1 it=2/2 loss=0.4\n", encoding="utf-8")
    assert follower.poll() == 0
    _append(tmp_path, "step epoch=2 it=1/2 loss=0.3\n")
    assert follower.poll() == 1
    # Rotated: a new file of the same name, longer than the old one.
    os.replace(tmp_path / "train.log", tmp_path / "train.log.1")
    padding = "noise\n" * 40
    _append(tmp_path, padding + "step epoch=2 it=1/2 loss=0.3\nstep epoch=2 it=2/2 loss=0.2\n")
    assert follower.poll() == 1
    assert _keys(tmp_path) == [("train", 1, 1), ("train", 1, 2), ("train", 2, 1), ("train", 2, 2)]


def test_a_restarted_follower_appends_and_never_repeats_a_point(tmp_path: Path) -> None:
    first = _follower(tmp_path)
    _append(tmp_path, "step epoch=1 it=1/2 loss=0.5\nstep epoch=1 it=2/2 loss=0.4\n")
    _append(tmp_path, "validated epoch=1 score=0.6\nstep epoch=2 it=1/2 loss=0.3\n")
    assert first.poll() == 4
    before = (tmp_path / "curves.jsonl").read_bytes()
    last_elapsed = read_curve(tmp_path / "curves.jsonl").points[-1].elapsed_s
    # The resumed training starts epoch 2 again and appends to the same log.
    _append(tmp_path, "resumed after epoch 1\nstep epoch=2 it=1/2 loss=0.31\n")
    _append(tmp_path, "step epoch=2 it=2/2 loss=0.2\nvalidated epoch=2 score=0.8\n")
    second = _follower(tmp_path)
    assert second.poll() == 2
    after = (tmp_path / "curves.jsonl").read_bytes()
    assert after.startswith(before)  # appended: the first part is untouched
    keys = _keys(tmp_path)
    assert len(keys) == len(set(keys)) == 6
    assert keys[-2:] == [("train", 2, 2), ("validation", 2, None)]
    points = read_curve(tmp_path / "curves.jsonl").points
    assert points[3].values == {"loss": 0.3}  # the first value of a repeated step is kept
    assert all(point.elapsed_s > last_elapsed for point in points[-2:])  # time goes on


def test_a_follower_killed_in_the_middle_of_a_write_leaves_no_merged_line(tmp_path: Path) -> None:
    """A kill in the middle of an append leaves half a line. The next follower ends it, so
    the half line is one skipped line and the points after it are read."""
    first = _follower(tmp_path)
    _append(tmp_path, "step epoch=1 it=1/3 loss=0.5\n")
    assert first.poll() == 1
    with (tmp_path / "curves.jsonl").open("a", encoding="utf-8") as handle:
        handle.write('{"kind":"train","epoch":1,"iteration":2,"elapsed_s":1.5,"val')
    _append(tmp_path, "step epoch=1 it=2/3 loss=0.4\n")
    second = _follower(tmp_path)
    _append(tmp_path, "step epoch=1 it=3/3 loss=0.3\n")
    assert second.poll() == 2
    assert _keys(tmp_path) == [("train", 1, 1), ("train", 1, 2), ("train", 1, 3)]
    assert read_curve(tmp_path / "curves.jsonl").skipped == 1


def test_a_step_counted_as_0_gives_no_point_so_writer_and_reader_agree(tmp_path: Path) -> None:
    follower = _follower(tmp_path)
    _append(tmp_path, "step epoch=1 it=0/3 loss=0.6\nstep epoch=1 it=1/3 loss=0.5\n")
    assert follower.poll() == 1
    curve = read_curve(tmp_path / "curves.jsonl")
    assert _keys(tmp_path) == [("train", 1, 1)] and curve.skipped == 0


def test_the_file_stops_growing_at_its_limit_and_says_so(tmp_path: Path) -> None:
    follower = _follower(tmp_path, max_bytes=420)
    for step in range(1, 30):
        _append(tmp_path, f"step epoch=1 it={step}/30 loss=0.5\n")
    written = follower.poll()
    lines = _lines(tmp_path)
    assert 0 < written < 29 and lines[-1]["kind"] == "truncated"
    size = (tmp_path / "curves.jsonl").stat().st_size
    assert size <= 420 + 80  # the limit plus the one closing line
    _append(tmp_path, "step epoch=1 it=30/30 loss=0.5\n")
    assert follower.poll() == 0 and (tmp_path / "curves.jsonl").stat().st_size == size
    curve = read_curve(tmp_path / "curves.jsonl")
    assert curve.truncated and len(curve.points) == written
    assert _follower(tmp_path).poll() == 0  # a restart stays stopped


def test_the_reader_skips_what_it_does_not_know_and_honours_its_limits(tmp_path: Path) -> None:
    follower = _follower(tmp_path)
    _append(tmp_path, "step epoch=1 it=1/2 loss=0.5\nstep epoch=1 it=2/2 loss=0.4\n")
    follower.poll()
    path = tmp_path / "curves.jsonl"
    with path.open("a", encoding="utf-8") as handle:
        handle.write('{"kind":"note","text":"from a later version"}\n')
        handle.write("not json\n")
        handle.write('{"kind":"train","epoch":0,"iteration":1,"elapsed_s":1,"values":{}}\n')
        handle.write('{"kind":"train","epoch":2,"iteration":true,"elapsed_s":1,"values":{}}\n')
        handle.write('{"kind":"validation","epoch":1,"elapsed_s":2.5,"values":{"score":null}}\n')
        handle.write('{"kind":"train","epoch":3,"iteration":1,"elapsed_s":3,"val')  # being written
    curve = read_curve(path)
    assert [point.kind for point in curve.points] == ["train", "train", "validation"]
    assert curve.skipped == 4 and not curve.truncated
    assert curve.points[-1].values == {"score": None}
    assert curve.header["run_id"] == "t1"
    limited = read_curve(path, max_points=1)
    assert len(limited.points) == 1 and limited.truncated
    cut = read_curve(path, max_bytes=path.read_bytes().index(b"\n", 200))
    assert cut.truncated and len(cut.points) < 3


def test_the_reader_skips_a_number_no_float_can_hold(tmp_path: Path) -> None:
    _follower(tmp_path)
    huge = "1" + "0" * 400  # valid JSON, but too large for a float
    with (tmp_path / "curves.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(f'{{"kind":"validation","epoch":1,"elapsed_s":1,"values":{{"s":{huge}}}}}\n')
        handle.write(f'{{"kind":"validation","epoch":1,"elapsed_s":{huge},"values":{{}}}}\n')
        handle.write('{"kind":"validation","epoch":1,"elapsed_s":Infinity,"values":{}}\n')
    curve = read_curve(tmp_path / "curves.jsonl")
    assert curve.points == () and curve.skipped == 3


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("", "not a training curve file"),
        ('{"kind":"train","epoch":1,"iteration":1,"elapsed_s":0,"values":{}}\n', "not a training"),
        ('{"format":"other","format_version":1,"kind":"header"}\n', "not a training curve file"),
        (
            '{"format":"coperceive-training-curve","format_version":2,"kind":"header"}\n',
            "format_version 2",
        ),
    ],
)
def test_the_reader_refuses_a_file_that_is_not_a_curve_of_this_version(
    tmp_path: Path, content: str, message: str
) -> None:
    path = tmp_path / "curves.jsonl"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(CurveError, match=message):
        read_curve(path)
    with pytest.raises(CurveError, match="Cannot read"):
        read_curve(tmp_path / "missing.jsonl")


def test_the_opencood_patterns_read_bar_lines_and_the_validation_sentence() -> None:
    """The OpenCOOD manifest's patterns against synthetic lines built to be matched by them:
    bracketed epoch and step counters with ``||`` before each named value (the names and
    values here are invented), and the validation sentence the pattern spells out, both
    counting epochs from 0."""
    train = load_manifest(OPENCOOD).train
    assert train is not None
    parser = LineParser(train.curve)
    bar = "[epoch 0][3/40] || Alpha: 1.25 || Beta Term: 0.5 || Gamma 2: 0.75:  8%|8  |"
    assert parser.parse(bar) == (
        "train",
        1,
        3,
        40,
        {"alpha": 1.25, "beta_term": 0.5, "gamma_2": 0.75},
    )
    other = "[epoch 11][40/40] || Alpha: 2e-3 || Delta Term: nan"
    assert parser.parse(other) == ("train", 12, 40, 40, {"alpha": 0.002, "delta_term": None})
    assert parser.parse("At epoch 0, the validation loss is 0.61") == (
        "validation",
        1,
        None,
        None,
        {"loss": 0.61},
    )
    assert parser.parse("another line: 0.25") is None
    assert parser.parse("[epoch 0][3/40] no terms here") is None
    assert train.checkpoints == "net_epoch{epoch}.pth" and train.curve.better == "lower"


def test_a_validation_sentence_right_after_a_progress_bar_in_the_same_line_is_read(
    tmp_path: Path,
) -> None:
    """A progress bar that ends without a line end has the next sentence of the log written
    straight after its last text, in the same line. The lines are synthetic, built from the
    OpenCOOD patterns with invented names and numbers: each epoch's bar is drawn three times
    (its last step twice) between carriage returns, and the validation sentence follows the
    last drawing with no line end between them."""
    train = load_manifest(OPENCOOD).train
    assert train is not None
    header = {"plugin": "opencood", "model": "synthetic", "run_id": "t1"}
    log, curve = tmp_path / "train.log", tmp_path / "curves.jsonl"
    follower = CurveFollower(log, curve, train.curve, header=header, clock=_Clock())
    for epoch, loss in ((0, 0.75), (1, 0.5)):
        bars = [
            f"[epoch {epoch}][{step}/2] || Alpha: {1.0 / (epoch + step):.3f} || Beta Term: 0.25:"
            "  50%|#####     |"
            for step in (1, 2, 2)
        ]
        sentence = f"At epoch {epoch}, the validation loss is {loss:.3f}\n"
        _append(tmp_path, "\r" + "\r".join(bars) + sentence)
    assert follower.poll() == 6
    assert _keys(tmp_path) == [
        ("train", 1, 1),
        ("train", 1, 2),
        ("validation", 1, None),
        ("train", 2, 1),
        ("train", 2, 2),
        ("validation", 2, None),
    ]
    points = read_curve(curve).points
    assert points[1].values == {"alpha": 0.5, "beta_term": 0.25}
    assert [point.values for point in points if point.kind == "validation"] == [
        {"loss": 0.75},
        {"loss": 0.5},
    ]
    assert follower.poll() == 0  # nothing new: no point twice
    # A restarted follower reads the same log again and repeats nothing.
    again = CurveFollower(log, curve, train.curve, header=header, clock=_Clock())
    assert again.poll() == 0
    checkpoints = [Checkpoint(epoch, f"net_epoch{epoch}.pth", 1, "") for epoch in (1, 2)]
    best, _ = best_checkpoint(checkpoints, points, "loss", "lower")
    assert best is not None and best.epoch == 2


def test_every_match_in_a_line_is_read_once_and_terms_stop_at_the_next_match() -> None:
    """Each match of the step or the validation expression in a line is one point, in the
    order of the text; a step's terms are searched only up to the next match, so the text of
    one point never counts for another. Invented patterns and lines."""
    spec = TrainCurve(
        train_line=r"step (?P<epoch>[0-9]+)/(?P<iteration>[0-9]+)",
        term=r"(?P<name>[a-z]+)=(?P<value>[-+0-9.eE]+)",
        validation_line=r"checked (?P<epoch>[0-9]+) loss=(?P<value>\S+)",
        validation_metric="loss",
        better="lower",
        epoch_base=1,
    )
    parser = LineParser(spec)
    line = "step 1/1 loss=0.5 aux=0.25 step 1/2 loss=0.4 checked 1 loss=0.3 tail=9"
    assert parser.points(line) == [
        ("train", 1, 1, None, {"loss": 0.5, "aux": 0.25}),
        ("train", 1, 2, None, {"loss": 0.4}),
        ("validation", 1, None, None, {"loss": 0.3}),
    ]
    assert parser.parse(line) == ("train", 1, 1, None, {"loss": 0.5, "aux": 0.25})
    # A step without terms gives no point, and the sentence after it is still read.
    assert parser.points("step 2/1 checked 2 loss=0.2") == [
        ("validation", 2, None, None, {"loss": 0.2})
    ]
    # Two expressions that match the same text: it is read once, as the step.
    both = LineParser(
        TrainCurve(
            train_line=r"(?P<epoch>[0-9]+):(?P<iteration>[0-9]+)",
            term=r" (?P<name>[a-z]+)=(?P<value>[0-9.]+)",
            validation_line=r"(?P<epoch>[0-9]+):(?P<value>[0-9]+)",
            validation_metric="loss",
            better="lower",
            epoch_base=1,
        )
    )
    assert both.points("3:4 loss=0.5") == [("train", 3, 4, None, {"loss": 0.5})]
    assert both.points("3:4 nothing") == []


def test_checkpoints_are_listed_by_epoch_with_size_and_time(tmp_path: Path) -> None:
    for epoch in (10, 2, 1):
        (tmp_path / f"ckpt-{epoch}.bin").write_bytes(b"x" * epoch)
    os.utime(tmp_path / "ckpt-2.bin", (1_700_000_000, 1_700_000_000))
    (tmp_path / "ckpt-x.bin").write_bytes(b"no epoch")
    (tmp_path / "ckpt-3.bin.tmp").write_bytes(b"unfinished")
    (tmp_path / "ckpt-4.bin").mkdir()
    (tmp_path / "ckpt-5.bin").symlink_to(tmp_path / "ckpt-1.bin")  # a link is not followed
    (tmp_path / "ckpt-7.bin; echo $(id) `id`").write_bytes(b"hostile name")
    found = list_checkpoints(tmp_path, "ckpt-{epoch}.bin")
    assert [(item.epoch, item.name, item.size_bytes) for item in found] == [
        (1, "ckpt-1.bin", 1),
        (2, "ckpt-2.bin", 2),
        (10, "ckpt-10.bin", 10),
    ]
    assert found[1].modified_utc == "2023-11-14T22:13:20Z"
    with pytest.raises(CurveError, match="Cannot list the run folder"):
        list_checkpoints(tmp_path / "missing", "ckpt-{epoch}.bin")


def _checkpoint(epoch: int) -> Checkpoint:
    return Checkpoint(epoch, f"ckpt-{epoch}.bin", 1, "2026-01-01T00:00:00Z")


def _validation(epoch: int, value: float | None, name: str = "score") -> CurvePoint:
    return CurvePoint("validation", epoch, None, None, float(epoch), {name: value})


def test_the_best_checkpoint_follows_the_named_validation_metric() -> None:
    checkpoints = [_checkpoint(epoch) for epoch in (1, 2, 3, 4)]
    points = [_validation(1, 0.5), _validation(2, 0.9), _validation(3, 0.9), _validation(4, None)]
    train_point = CurvePoint("train", 4, 1, 2, 9.0, {"score": 5.0})  # not a validation value
    best, reason = best_checkpoint(checkpoints, [*points, train_point], "score", "higher")
    # Epochs 2 and 3 tie: the earliest wins, and the reason says so.
    assert best == checkpoints[1]
    assert "0.9 at epoch 2" in reason and "earliest wins" in reason
    lowest, reason = best_checkpoint(checkpoints, points, "score", "lower")
    assert lowest == checkpoints[0] and "lower is better" in reason


def test_no_best_checkpoint_without_a_validation_value_for_a_listed_epoch() -> None:
    checkpoints = [_checkpoint(1), _checkpoint(2)]
    assert best_checkpoint([], [_validation(1, 0.5)], "score", "higher") == (
        None,
        "the run folder holds no checkpoint yet",
    )
    # Validation exists, but under another name, for another epoch, or without a number.
    points = [_validation(1, 0.5, "loss"), _validation(3, 0.9), _validation(2, None)]
    best, reason = best_checkpoint(checkpoints, points, "score", "higher")
    assert best is None and "no checkpoint has a validation value named 'score'" in reason
