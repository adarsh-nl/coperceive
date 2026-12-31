# SPDX-License-Identifier: Apache-2.0
"""``coperceive model train`` run locally against the fake trainer: the manifest's train
block, the refusals, the child's argv, the curve file, the checkpoint list, the best
checkpoint and a resume that repeats no point. Nothing here trains a model or calls a
scheduler; ``tests/fake_trainer`` prints log lines of an invented form and writes checkpoint
files named as its manifest says."""

from __future__ import annotations

import errno
import json
import os
import shlex
import signal
import subprocess
from dataclasses import replace
from pathlib import Path
from types import FrameType
from typing import Any, cast

import pytest
import yaml
from coperceive.cli import main
from coperceive.models.curve import (
    CURVE_FILE,
    Checkpoint,
    CurveFollower,
    list_checkpoints,
    read_curve,
)
from coperceive.models.spec import ModelSpecError, load_manifest, parse_manifest, select_model
from coperceive.models.train import (
    TrainError,
    TrainRequest,
    check_request,
    run_training,
    train_argv,
)
from coperceive.store import write_scene

from tests.cooperative import cooperative_scene
from tests.fake_model_plugin import MANIFEST as NO_TRAIN
from tests.fake_trainer import MANIFEST as FAKE


@pytest.fixture
def inputs(tmp_path: Path) -> dict[str, Path]:
    tmp_path = tmp_path.resolve()
    config = tmp_path / "train.cfg"
    config.write_text("iterations=3\nscores=0.5,0.9,0.9,0.2\n", encoding="utf-8")
    for name in ("data-train", "data-validate"):
        (tmp_path / name).mkdir()
    return {
        "config": config,
        "train": tmp_path / "data-train",
        "validate": tmp_path / "data-validate",
        "out": tmp_path / "runs",
    }


def _cli(inputs: dict[str, Path], *extra: str, run_id: str = "t1") -> list[str]:
    return [
        "model",
        "train",
        "--manifest",
        str(FAKE),
        "--config",
        str(inputs["config"]),
        "--train-root",
        str(inputs["train"]),
        "--validate-root",
        str(inputs["validate"]),
        "--out",
        str(inputs["out"]),
        "--run-id",
        run_id,
        *extra,
    ]


def _request(inputs: dict[str, Path], **changes: Any) -> TrainRequest:
    values: dict[str, Any] = {
        "out_root": inputs["out"],
        "run_id": "t1",
        "config": inputs["config"],
        "train_root": inputs["train"],
        "validate_root": inputs["validate"],
    }
    values.update(changes)
    return TrainRequest(**values)


def _payload() -> dict[str, Any]:
    return cast(dict[str, Any], yaml.safe_load(FAKE.read_text(encoding="utf-8")))


# -- the manifest's train block ------------------------------------------------------------


def test_the_train_block_is_optional_and_read_into_the_manifest() -> None:
    assert load_manifest(NO_TRAIN).train is None
    train = load_manifest(FAKE).train
    assert train is not None
    assert train.needs == ("config", "train_root", "validate_root")
    assert train.overrides == ("schedule",)
    assert (train.gpu, train.cpus, train.memory_gb) == (True, 2, 3)
    assert train.checkpoints == "ckpt-{epoch}.bin"
    assert (train.curve.validation_metric, train.curve.better, train.curve.epoch_base) == (
        "score",
        "higher",
        1,
    )


@pytest.mark.parametrize(
    ("path", "value", "message"),
    [
        (("command",), ["{python}", "{nope}"], "train.command: unknown placeholder"),
        (("command",), ["{python}", "{option:missing}"], "train.command: {option:missing}"),
        (("needs",), ["config", "weights"], "train.needs"),
        (("needs",), ["config", "config"], "train.needs"),
        (("limit",), "epochs", "train.limit: unknown key"),
        (("overrides",), ["a.b"], "train.overrides"),
        (("resources", "cpus"), 0, "train.resources"),
        (("writes", "checkpoints"), "ckpt.bin", "train.writes.checkpoints"),
        (("writes", "checkpoints"), "sub/ckpt-{epoch}.bin", "train.writes.checkpoints"),
        (("writes", "checkpoints"), "{epoch}-{epoch}", "train.writes.checkpoints"),
        (("writes", "curve", "train_line"), "(", "train.writes.curve.train_line"),
        (("writes", "curve", "train_line"), "epoch=(?P<epoch>.)", "group 'iteration'"),
        (("writes", "curve", "term"), "(?P<name>a)", "group 'value'"),
        (("writes", "curve", "validation_line"), "(?P<epoch>.)", "group 'value'"),
        (("writes", "curve", "better"), "bigger", "train.writes.curve.better"),
        (("writes", "curve", "epoch_base"), 2, "train.writes.curve.epoch_base"),
        (("writes", "curve", "validation_metric"), "Val Loss", "validation_metric"),
        (("writes", "surprise"), 1, "train.writes.surprise: unknown key"),
    ],
)
def test_a_malformed_train_block_is_refused_with_its_key_path(
    path: tuple[str, ...], value: object, message: str
) -> None:
    payload = _payload()
    node = payload["train"]
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value
    with pytest.raises(ModelSpecError) as caught:
        parse_manifest(payload, source=FAKE)
    assert message in str(caught.value)


def test_a_train_block_without_a_validation_line_is_allowed() -> None:
    payload = _payload()
    del payload["train"]["writes"]["curve"]["validation_line"]
    train = parse_manifest(payload, source=FAKE).train
    assert train is not None and train.curve.validation_line is None


# -- refusals before anything starts -------------------------------------------------------


def test_a_plugin_without_a_train_block_cannot_train(
    inputs: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    argv = _cli(inputs)
    argv[argv.index(str(FAKE))] = str(NO_TRAIN)
    with pytest.raises(SystemExit) as caught:
        main(argv)
    assert caught.value.code == 1
    assert "does not declare training" in capsys.readouterr().err
    assert not inputs["out"].exists()


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"config": None}, "needs --config"),
        ({"validate_root": None}, "needs --validate-root"),
        ({"config": Path("/nonexistent/train.cfg")}, "is not a file that exists"),
        ({"train_root": Path("/nonexistent/data")}, "is not a folder that exists"),
        ({"run_id": "bad id"}, "run id"),
        ({"run_id": "$(id)"}, "run id"),
        ({"run_id": "-x1"}, "starts with '-'"),
        ({"run_id": "--slurm"}, "starts with '-'"),
        ({"epochs": 0}, "--epochs must be at least 1"),
        ({"seed": -1}, "--seed must be between"),
        ({"overrides": ("schedule.rate=0.5", "schedule.rate=0.6")}, "twice"),
        ({"overrides": ("model.name=3",)}, "is not accepted"),
        ({"overrides": ("schedule=3",)}, "is not accepted"),
        ({"overrides": ("schedule.rate=$(id)",)}, "is not accepted"),
        ({"overrides": ("schedule.rate=`id`",)}, "is not accepted"),
        ({"overrides": ("schedule.rate=1 2",)}, "is not accepted"),
        ({"overrides": ("schedule.rate='x'",)}, "is not accepted"),
        ({"overrides": ("-schedule.rate=1",)}, "is not accepted"),
        ({"overrides": ("schedule.räte=1",)}, "is not accepted"),
        ({"options": {"unknown": "1"}}, "unknown option"),
        ({"resume_from": Path("/nonexistent/ckpt-1.bin")}, "is not a checkpoint file"),
        ({"out_root": Path("runs\nx")}, "control character"),
    ],
)
def test_a_request_the_plugin_cannot_train_from_is_refused(
    inputs: dict[str, Path], changes: dict[str, Any], message: str
) -> None:
    manifest = load_manifest(FAKE)
    spec = select_model(manifest, None)
    with pytest.raises((TrainError, ModelSpecError)) as caught:
        check_request(manifest, spec, _request(inputs, **changes))
    assert message in str(caught.value)


def test_resume_from_must_be_named_like_a_checkpoint(inputs: dict[str, Path]) -> None:
    manifest = load_manifest(FAKE)
    other = inputs["config"]  # an existing file, but not a checkpoint
    with pytest.raises(TrainError, match="is not a checkpoint file"):
        check_request(manifest, select_model(manifest, None), _request(inputs, resume_from=other))


# -- the child's argv ----------------------------------------------------------------------


def test_resume_is_the_same_argv_plus_the_resume_pair(inputs: dict[str, Path]) -> None:
    manifest = load_manifest(FAKE)
    spec = select_model(manifest, None)
    checkpoint = inputs["out"] / "t1" / "ckpt-2.bin"
    plain = _request(
        inputs, epochs=4, seed=7, overrides=("schedule.rate=0.5",), options={"mode": "x"}
    )
    resumed = _request(
        inputs,
        epochs=4,
        seed=7,
        overrides=("schedule.rate=0.5",),
        options={"mode": "x"},
        resume_from=checkpoint,
    )
    python = Path("/opt/env/bin/python")
    first = train_argv(manifest, spec, plain, python=python)
    second = train_argv(manifest, spec, resumed, python=python)
    assert second == [*first, "--resume-from", str(checkpoint)]
    run_dir = inputs["out"].resolve() / "t1"
    assert first == [
        str(python),
        str(FAKE.parent / "trainer.py"),
        "--model",
        "default",
        "--mode",
        "x",
        "--run-dir",
        str(run_dir),
        "--config",
        str(inputs["config"]),
        "--train-root",
        str(inputs["train"]),
        "--validate-root",
        str(inputs["validate"]),
        "--epochs",
        "4",
        "--seed",
        "7",
        "--override",
        "schedule.rate=0.5",
    ]


def test_a_checkpoint_behind_a_link_keeps_the_links_name(
    inputs: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The entry recognises a checkpoint by its file name, so the path is made absolute but
    a link is not replaced by the file it points to."""
    folder = tmp_path.resolve() / "kept"
    folder.mkdir()
    (folder / "final-weights.bin").write_bytes(b"x")
    (folder / "ckpt-2.bin").symlink_to(folder / "final-weights.bin")
    monkeypatch.chdir(folder)
    manifest = load_manifest(FAKE)
    spec = select_model(manifest, None)
    request = _request(inputs, epochs=3, resume_from=Path("ckpt-2.bin"))
    check_request(manifest, spec, request)
    argv = train_argv(manifest, spec, request, python=Path("/p"))
    assert argv[-2:] == ["--resume-from", str(folder / "ckpt-2.bin")]


def test_relative_paths_reach_the_child_absolute(
    inputs: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A relative path, even one that starts with a dash, is one absolute argv element."""
    odd = tmp_path.resolve() / "-odd dir"
    odd.mkdir()
    (odd / "-c $x `y` 'q' é.cfg").write_text("iterations=1\n", encoding="utf-8")
    monkeypatch.chdir(odd)
    manifest = load_manifest(FAKE)
    request = _request(inputs, config=Path("-c $x `y` 'q' é.cfg"), out_root=Path("-runs"))
    argv = train_argv(manifest, select_model(manifest, None), request, python=Path("/p"))
    assert argv[argv.index("--config") + 1] == str(odd / "-c $x `y` 'q' é.cfg")
    assert argv[argv.index("--run-dir") + 1] == str(odd / "-runs" / "t1")


# -- the whole local path ------------------------------------------------------------------


def test_train_then_list_then_resume_without_a_repeated_point(
    inputs: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    main(_cli(inputs, "--epochs", "2", "--seed", "7", "--override", "schedule.rate=0.5"))
    out = capsys.readouterr().out
    run_dir = inputs["out"].resolve() / "t1"
    assert f"run folder {run_dir}" in out and f"log {run_dir / 'train.log'}" in out
    assert "training exit 0: 8 curve points, 2 checkpoints" in out
    log = (run_dir / "train.log").read_text(encoding="utf-8")
    assert log.count("step epoch=") == 6 and "validated epoch=2 score=0.9" in log
    curve = read_curve(run_dir / "curves.jsonl")
    assert curve.header["plugin"] == "faketrain" and curve.header["model"] == "default"
    keys = [(point.kind, point.epoch, point.iteration) for point in curve.points]
    assert keys == [
        ("train", 1, 1),
        ("train", 1, 2),
        ("train", 1, 3),
        ("validation", 1, None),
        ("train", 2, 1),
        ("train", 2, 2),
        ("train", 2, 3),
        ("validation", 2, None),
    ]
    assert set(curve.points[0].values) == {"loss", "aux_term"}
    assert curve.points[3].values == {"score": 0.5}
    # What the child got: the argv of the spec, the allow-listed environment, no path leaks.
    argv = json.loads((run_dir / "argv.json").read_text(encoding="utf-8"))
    assert argv[argv.index("--seed") + 1] == "7" and "--resume-from" not in argv
    names = set(json.loads((run_dir / "env.json").read_text(encoding="utf-8")))
    assert {"PYTHONPATH", "PYTHONUNBUFFERED", "COPERCEIVE_MODEL_WORK"} <= names
    assert not any(name.startswith("SLURM_") for name in names)
    text = (run_dir / "curves.jsonl").read_text(encoding="utf-8")
    assert str(inputs["out"]) not in text and "/" not in text

    # The checkpoint list and the best checkpoint (scores 0.5 then 0.9: epoch 2).
    listing = ["model", "checkpoints", "--manifest", str(FAKE), "--out", str(inputs["out"])]
    main([*listing, "--run-id", "t1"])
    out = capsys.readouterr().out
    assert "ckpt-1.bin" in out and "ckpt-2.bin" in out
    assert "best: ckpt-2.bin (validation score 0.9 at epoch 2, higher is better)" in out
    assert f"--resume-from {run_dir / 'ckpt-2.bin'}" in out

    # The same command again is refused: the folder holds a run.
    with pytest.raises(SystemExit) as caught:
        main(_cli(inputs, "--epochs", "4"))
    assert caught.value.code == 1
    err = capsys.readouterr().err
    assert "already holds a training run (2 checkpoints)" in err
    assert f"--resume-from {run_dir / 'ckpt-2.bin'}" in err

    # Resume: the same command with --resume-from; epochs 3 and 4 are appended.
    before = (run_dir / "curves.jsonl").read_bytes()
    main(_cli(inputs, "--epochs", "4", "--seed", "7", "--resume-from", str(run_dir / "ckpt-2.bin")))
    assert "training exit 0: 8 curve points, 4 checkpoints" in capsys.readouterr().out
    after = (run_dir / "curves.jsonl").read_bytes()
    assert after.startswith(before)
    resumed = read_curve(run_dir / "curves.jsonl")
    keys = [(point.kind, point.epoch, point.iteration) for point in resumed.points]
    assert len(keys) == len(set(keys)) == 16 and keys[8] == ("train", 3, 1)
    resumed_log = (run_dir / "train.log").read_text(encoding="utf-8")
    assert resumed_log.startswith(log) and "resumed after epoch 2" in resumed_log
    assert resumed_log.count("step epoch=") == 12 and resumed_log.count("step epoch=2 ") == 3
    assert sorted(path.name for path in run_dir.glob("ckpt-*.bin")) == [
        "ckpt-1.bin",
        "ckpt-2.bin",
        "ckpt-3.bin",
        "ckpt-4.bin",
    ]
    elapsed = [point.elapsed_s for point in resumed.points]
    assert elapsed == sorted(elapsed)

    # Scores 0.5, 0.9, 0.9, 0.2: epochs 2 and 3 tie, the earliest wins; JSON for programs.
    main([*listing, "--run-id", "t1", "--json"])
    document = json.loads(capsys.readouterr().out)
    assert document["format"] == "coperceive-training-checkpoints"
    assert [item["epoch"] for item in document["checkpoints"]] == [1, 2, 3, 4]
    assert [item["validation"] for item in document["checkpoints"]] == [0.5, 0.9, 0.9, 0.2]
    assert document["best"] == "ckpt-2.bin" and "earliest wins" in document["reason"]
    assert str(inputs["out"]) not in json.dumps(document)


def test_a_start_that_wrote_no_checkpoint_can_be_run_again_under_the_same_run_id(
    inputs: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    """A start the entry refuses leaves only the log; the corrected command then trains in
    the same run folder and the log keeps both."""
    with pytest.raises(SystemExit) as caught:
        main(_cli(inputs, "--epochs", "1", "--option", "mode=refuse"))
    assert caught.value.code == 3
    assert "fake trainer: refusing as asked" in capsys.readouterr().err
    run_dir = inputs["out"].resolve() / "t1"
    assert sorted(path.name for path in run_dir.glob("ckpt-*.bin")) == []
    first = (run_dir / "train.log").read_text(encoding="utf-8")
    assert first == "fake trainer: refusing as asked\n"
    main(_cli(inputs, "--epochs", "1"))
    assert "training exit 0: 4 curve points, 1 checkpoint\n" in capsys.readouterr().out
    log = (run_dir / "train.log").read_text(encoding="utf-8")
    assert log.startswith(first) and log.count("step epoch=1 ") == 3


def test_a_link_named_like_a_checkpoint_refuses_a_new_start_but_is_not_listed(
    inputs: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A new start is refused for a link as for a file; the listing names plain files only,
    so it offers no link as the best checkpoint or as the one to resume from."""
    run_dir = inputs["out"].resolve() / "t1"
    run_dir.mkdir(parents=True)
    (tmp_path / "elsewhere.bin").write_bytes(b"x")
    (run_dir / "ckpt-1.bin").symlink_to(tmp_path / "elsewhere.bin")
    with pytest.raises(SystemExit) as caught:
        main(_cli(inputs, "--epochs", "1"))
    assert caught.value.code == 1
    assert "already holds a training run (1 checkpoint)" in capsys.readouterr().err
    listing = ["model", "checkpoints", "--manifest", str(FAKE), "--out", str(inputs["out"])]
    main([*listing, "--run-id", "t1"])
    out = capsys.readouterr().out
    assert "best: none (the run folder holds no checkpoint yet)" in out
    assert "ckpt-1.bin" not in out and "resume:" not in out


def test_the_resume_hint_quotes_a_path_for_the_shell(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out_root = tmp_path / "my runs $x"
    (out_root / "t1").mkdir(parents=True)
    (out_root / "t1" / "ckpt-1.bin").write_bytes(b"x")
    listing = ["model", "checkpoints", "--manifest", str(FAKE), "--out", str(out_root)]
    main([*listing, "--run-id", "t1"])
    hint = capsys.readouterr().out.splitlines()[-1]
    path = str(out_root.resolve() / "t1" / "ckpt-1.bin")
    assert hint == f"resume: the same model train command with --resume-from '{path}'"
    assert shlex.split(hint)[-1] == path


def test_the_checkpoint_listing_refuses_with_a_reason(
    inputs: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    listing = ["model", "checkpoints", "--out", str(inputs["out"])]
    # A plugin without a train block has nothing to list.
    with pytest.raises(SystemExit) as caught:
        main([*listing, "--manifest", str(NO_TRAIN), "--run-id", "t1"])
    assert caught.value.code == 1
    assert "does not declare training" in capsys.readouterr().err
    # A run id that is not one, and a run folder that does not exist.
    for run_id, message in (("a/b", "may contain only"), ("t9", "Check --out and --run-id")):
        with pytest.raises(SystemExit) as caught:
            main([*listing, "--manifest", str(FAKE), "--run-id", run_id])
        assert caught.value.code == 1
        assert message in capsys.readouterr().err
    # A curve file that is not one is named, not ignored.
    run_dir = inputs["out"].resolve() / "t1"
    run_dir.mkdir(parents=True)
    (run_dir / "ckpt-1.bin").write_bytes(b"x")
    (run_dir / "curves.jsonl").write_text('{"kind": "train"}\n', encoding="utf-8")
    with pytest.raises(SystemExit) as caught:
        main([*listing, "--manifest", str(FAKE), "--run-id", "t1"])
    assert caught.value.code == 1
    assert "is not a training curve file" in capsys.readouterr().err
    # Without a curve file the checkpoints are listed and none is called best.
    (run_dir / "curves.jsonl").unlink()
    main([*listing, "--manifest", str(FAKE), "--run-id", "t1", "--json"])
    document = json.loads(capsys.readouterr().out)
    assert [item["name"] for item in document["checkpoints"]] == ["ckpt-1.bin"]
    assert document["best"] is None
    assert "no checkpoint has a validation value" in document["reason"]


def test_a_failed_training_exits_3_and_shows_the_end_of_its_log(
    inputs: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as caught:
        main(_cli(inputs, "--epochs", "3", "--option", "mode=fail"))
    assert caught.value.code == 3
    captured = capsys.readouterr()
    assert "ended with exit code 7" in captured.err
    assert "fake trainer: failing as asked" in captured.err
    # What it finished is kept and listed.
    run_dir = inputs["out"].resolve() / "t1"
    assert (run_dir / "ckpt-1.bin").is_file()
    assert len(read_curve(run_dir / "curves.jsonl").points) == 4


def test_a_log_that_ends_in_half_a_line_gives_no_point_for_it(inputs: dict[str, Path]) -> None:
    manifest = load_manifest(FAKE)
    request = _request(inputs, epochs=1, options={"mode": "cut"})
    report = run_training(
        manifest, select_model(manifest, None), request, parent_env={}, poll_s=0.02
    )
    assert report.exit_code == 0 and not report.stopped
    assert (report.run_dir / "train.log").read_bytes().endswith(b"loss=0.1")
    curve = read_curve(report.run_dir / "curves.jsonl")
    assert max(point.epoch for point in curve.points) == 1 and report.points == 4


def test_step_lines_ended_by_carriage_returns_reach_the_curve(inputs: dict[str, Path]) -> None:
    """A progress bar ends its updates with a carriage return, not a line end: each update
    is a step line of its own."""
    manifest = load_manifest(FAKE)
    request = _request(inputs, epochs=2, options={"mode": "carriage"})
    report = run_training(
        manifest, select_model(manifest, None), request, parent_env={}, poll_s=0.02
    )
    assert report.exit_code == 0 and report.points == 8
    log = (report.run_dir / "train.log").read_bytes()
    assert log.count(b"\r") == 6 and log.count(b"\n") == 2
    keys = [(p.kind, p.epoch, p.iteration) for p in read_curve(report.run_dir / CURVE_FILE).points]
    assert keys == [
        ("train", 1, 1),
        ("train", 1, 2),
        ("train", 1, 3),
        ("validation", 1, None),
        ("train", 2, 1),
        ("train", 2, 2),
        ("train", 2, 3),
        ("validation", 2, None),
    ]


def test_a_curve_file_that_cannot_be_written_does_not_end_the_training(
    inputs: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A full disk while following: one message, the training goes on to its end, and the
    exit code is the training's."""
    calls: list[int] = []

    def full(_self: CurveFollower) -> int:
        calls.append(1)
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(CurveFollower, "poll", full)
    main(_cli(inputs, "--epochs", "2"))
    captured = capsys.readouterr()
    assert "training exit 0: 0 curve points, 2 checkpoints" in captured.out
    assert captured.err.count("could not be written") == 1 and len(calls) == 1
    assert "No space left on device" in captured.err and "The training continues" in captured.err
    run_dir = inputs["out"].resolve() / "t1"
    assert sorted(path.name for path in run_dir.glob("ckpt-*.bin")) == ["ckpt-1.bin", "ckpt-2.bin"]


def test_an_error_while_following_stops_the_training_before_it_is_reported(
    inputs: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The training runs in its own session, so an error in the loop must not leave it
    running: it is stopped and waited for, then the error goes on."""
    started: list[Any] = []
    real_popen = subprocess.Popen

    def popen(*args: Any, **kwargs: Any) -> Any:
        process: Any = real_popen(*args, **kwargs)
        started.append(process)
        return process

    def broken(_self: CurveFollower) -> int:
        raise RuntimeError("synthetic follower fault")

    monkeypatch.setattr(CurveFollower, "poll", broken)
    monkeypatch.setattr(subprocess, "Popen", popen)
    manifest = load_manifest(FAKE)
    request = _request(inputs, epochs=1, options={"mode": "wait"})  # sleeps 60 s per step
    with pytest.raises(RuntimeError, match="synthetic follower fault"):
        run_training(manifest, select_model(manifest, None), request, parent_env={}, poll_s=0.02)
    (process,) = started
    ended = process.poll() is not None
    if not ended:  # clean up before the assertion fails
        process.kill()
        process.wait()
    assert ended


@pytest.mark.parametrize(
    ("content", "fact"),
    [
        ('{"kind": "train"}\n', "is not a training curve file"),
        (
            '{"format":"coperceive-training-curve","format_version":2,"kind":"header"}\n',
            "has format_version 2",
        ),
        (
            '{"format":"coperceive-training-curve","format_version":1,"kind":"header",'
            '"plugin":"faketrain","model":"other","run_id":"t1"}\n',
            "was started for model 'other', not 'default'.",
        ),
    ],
)
def test_a_curve_file_that_cannot_be_continued_refuses_the_start(
    inputs: dict[str, Path], capsys: pytest.CaptureFixture[str], content: str, fact: str
) -> None:
    run_dir = inputs["out"].resolve() / "t1"
    run_dir.mkdir(parents=True)
    (run_dir / CURVE_FILE).write_text(content, encoding="utf-8")
    with pytest.raises(SystemExit) as caught:
        main(_cli(inputs, "--epochs", "1"))
    assert caught.value.code == 1
    err = capsys.readouterr().err
    assert "The run folder's curve file cannot be continued" in err and fact in err
    assert "Move it away or choose another --run-id. Nothing was started." in err
    assert "Point at" not in err and "Read it with" not in err
    assert sorted(path.name for path in run_dir.iterdir()) == [CURVE_FILE]  # nothing started


def test_a_training_ended_by_a_signal_is_reported_by_the_signals_name(
    inputs: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as caught:
        main(_cli(inputs, "--epochs", "2", "--option", "mode=kill-self"))
    assert caught.value.code == 3
    captured = capsys.readouterr()
    assert "training ended by signal SIGKILL: 1 curve point, 0 checkpoints" in captured.out
    assert "The training process was ended by signal SIGKILL." in captured.err
    assert "exit code" not in captured.err


def test_a_term_signal_stops_the_training_and_exits_4(
    inputs: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    """The scheduler's TERM at the time limit: the child is stopped, what the log held is
    in the curve file, and the exit code says the run was stopped."""
    with pytest.raises(SystemExit) as caught:
        main(_cli(inputs, "--epochs", "2", "--option", "mode=signal-parent"))
    assert caught.value.code == 4
    assert "was stopped" in capsys.readouterr().err
    run_dir = inputs["out"].resolve() / "t1"
    assert (run_dir / "train.log").read_text(encoding="utf-8").count("step epoch=") == 1
    keys = [(p.epoch, p.iteration) for p in read_curve(run_dir / "curves.jsonl").points]
    assert keys == [(1, 1)]


@pytest.mark.parametrize(
    ("mode", "status", "ended"),
    [
        ("", 0, "training exit 0: 8 curve points, 2 checkpoints"),
        ("kill-self", 4, "training ended by signal SIGKILL: 1 curve point, 0 checkpoints"),
    ],
)
def test_a_stop_just_after_the_training_ended_does_not_hide_a_finished_one(
    inputs: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    mode: str,
    status: int,
    ended: str,
) -> None:
    """TERM comes after the training process has ended and before the command has looked. A
    training that ended with 0 is finished; one that a signal ended was stopped, because a
    scheduler can signal the training process itself too."""
    real_popen = subprocess.Popen

    def popen(*args: Any, **kwargs: Any) -> Any:
        process: Any = real_popen(*args, **kwargs)
        if kwargs.get("start_new_session"):  # the training
            process.wait(timeout=30)
            os.kill(os.getpid(), signal.SIGTERM)
        return process

    monkeypatch.setattr(subprocess, "Popen", popen)
    code: object = 0
    try:
        main(_cli(inputs, "--epochs", "2", *(["--option", f"mode={mode}"] if mode else [])))
    except SystemExit as exc:
        code = exc.code
    captured = capsys.readouterr()
    assert code == status and ended in captured.out
    assert ("Training was stopped before it ended." in captured.err) == (status == 4)


def test_a_second_stop_cannot_cut_off_the_closing_lines(
    inputs: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """TERM comes again when the training has already ended: once while its checkpoints are
    listed, once while the first closing line is made. Neither may reach what this process
    does with a TERM outside the command (by default it would end it there); this test puts
    a handler of its own in that place and finds it back afterwards."""
    sent: list[str] = []
    reached: list[int] = []

    def own(signum: int, _frame: FrameType | None) -> None:
        reached.append(signum)

    def listing(run_dir: Path, template: str) -> list[Checkpoint]:
        sent.append("listing")
        os.kill(os.getpid(), signal.SIGTERM)
        return list_checkpoints(run_dir, template)

    def name(code: int) -> str:
        sent.append("closing line")
        os.kill(os.getpid(), signal.SIGTERM)
        return signal.Signals(-code).name

    monkeypatch.setattr("coperceive.models.train.list_checkpoints", listing)
    monkeypatch.setattr("coperceive.models.commands._signal_name", name)
    before = signal.signal(signal.SIGTERM, own)
    try:
        with pytest.raises(SystemExit) as caught:
            main(_cli(inputs, "--epochs", "2", "--option", "mode=signal-parent"))
        after = signal.getsignal(signal.SIGTERM)
    finally:
        signal.signal(signal.SIGTERM, before)
    assert (sent, reached) == (["listing", "closing line"], [])
    assert caught.value.code == 4 and after is own
    captured = capsys.readouterr()
    assert "training ended by signal SIGTERM: 1 curve point, 0 checkpoints" in captured.out
    assert "Training was stopped before it ended." in captured.err


def test_the_child_gets_no_secret_and_only_the_allow_listed_environment(
    inputs: dict[str, Path], tmp_path: Path
) -> None:
    payload = _payload()
    payload["environment"]["secrets"] = ["FAKE_TOKEN"]
    payload["train"]["command"][1] = str(FAKE.parent / "trainer.py")
    manifest_path = tmp_path / "model.yaml"
    manifest_path.write_text(yaml.safe_dump(payload), encoding="utf-8")
    manifest = load_manifest(manifest_path)
    parent = {"FAKE_TOKEN": "s3cret-value", "SLURM_PROCID": "0", "RANK": "0", "HOME": "/h"}
    report = run_training(
        manifest,
        select_model(manifest, None),
        _request(inputs, epochs=1),
        parent_env=parent,
        poll_s=0.02,
    )
    assert report.exit_code == 0
    names = set(json.loads((report.run_dir / "env.json").read_text(encoding="utf-8")))
    assert "HOME" in names and not names & {"FAKE_TOKEN", "SLURM_PROCID", "RANK"}


@pytest.mark.parametrize(
    "extra",
    [["--submit"], ["--stage-data"], ["--slurm-time", "01:00:00"]],
    ids=["submit", "stage-data", "slurm-time"],
)
def test_an_option_that_changes_the_job_needs_slurm(
    inputs: dict[str, Path], capsys: pytest.CaptureFixture[str], extra: list[str]
) -> None:
    flag = extra[0]
    with pytest.raises(SystemExit) as caught:
        main(_cli(inputs, *extra))
    assert caught.value.code == 1
    err = capsys.readouterr().err
    assert f"{flag} needs --slurm: it applies only to a Slurm job." in err
    assert f"Add --slurm to write the job script, or leave out {flag} to train here." in err
    assert not inputs["out"].exists()


@pytest.mark.parametrize(
    "extra",
    [
        ["--slurm-partition", "test-partition"],
        ["--slurm-gres", "gpu:typea:1"],
        ["--slurm-constraint", "feata|featb"],
        ["--slurm-logs", "/nonexistent/logs"],
        ["--slurm-python", "/nonexistent/python"],
        ["--slurm-scratch-template", "/scratch/$USER/$SLURM_JOB_ID"],
    ],
    ids=["partition", "gres", "constraint", "logs", "python", "scratch-template"],
)
def test_the_jobs_site_options_are_ignored_without_slurm_as_by_model_run(
    inputs: dict[str, Path],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    extra: list[str],
) -> None:
    """Without --slurm the options that only describe where a job runs change nothing: the
    training runs here and no job script is written. ``model run`` does the same with them."""
    main(_cli(inputs, "--epochs", "1", *extra))
    assert "training exit 0: 4 curve points, 1 checkpoint\n" in capsys.readouterr().out
    assert not (inputs["out"] / ".slurm").exists()
    scenes = tmp_path / "scenes"
    write_scene(replace(cooperative_scene(), scene_id="coop"), scenes / "coop")
    predictions = tmp_path / "predictions"
    run = ["model", "run", "--manifest", str(NO_TRAIN), "--scenes", str(scenes)]
    main([*run, "--out", str(predictions), "--run-id", "r1", *extra])
    assert "scenes 1 frames 7 cached 0 boxes 10" in capsys.readouterr().out
    assert not (predictions / ".slurm").exists()
