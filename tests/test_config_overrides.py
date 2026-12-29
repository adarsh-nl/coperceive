# SPDX-License-Identifier: Apache-2.0
"""Config overrides: one canonical option value, checked against the checkpoint's own config.

The format (``coperceive.models.overrides``), the manifest rules, ``coperceive model
overrides`` (the plugin's check, here the OpenCOOD plugin's real worker on a synthetic
archive, in this test's interpreter), ``experiment plan`` (the check before a job is written,
and the same job as ``model run --slurm``), the cache key, ``run.json`` and the capsule.
Every checkpoint and value here is synthetic; no scheduler is reached.
"""

from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import shlex
import shutil
import socket
import zipfile
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import yaml
from coperceive.cli import main
from coperceive.models import overrides as config_overrides
from coperceive.models.overrides import Override, OverridesError
from coperceive.models.spec import ModelSpecError, check_options, load_manifest, select_model
from coperceive.models.train import TrainError, TrainRequest, check_request
from coperceive.repro.capsule import (
    capsule_problems,
    experiment_id,
    overrides_text,
    scene_ids_sha256,
)
from coperceive.repro.export import check_card
from coperceive.store import write_scene

from tests.cooperative import cooperative_scene
from tests.fake_model_plugin import MANIFEST as FAKE
from tests.opencood_plugin import MANIFEST as OPENCOOD
from tests.opencood_plugin import (
    config_bytes,
    copy_plugin_for_tests,
    fake_config,
    load,
    write_checkpoint,
)
from tests.test_repro_capsule import capsule

THRESHOLD = ["postprocess", "target_args", "score_threshold"]
AWKWARD = "-x it's $HOME `id` é"
SCRATCH = "/scratch/$USER/$SLURM_JOB_ID"
# The cases the desktop app reads too (web/src/desktop/overridesText.test.ts): its form
# writes the same text, and it shows the same diff.
VECTORS: dict[str, Any] = json.loads(
    (Path(__file__).parent / "fixtures" / "config_overrides" / "vectors.json").read_text(
        encoding="utf-8"
    )
)


def _text(*rows: tuple[list[str], object]) -> str:
    return config_overrides.canonical([Override(tuple(path), value) for path, value in rows])


# -- the format ----------------------------------------------------------------------------


def test_the_canonical_text_sorts_by_path_and_keeps_non_ascii_letters() -> None:
    text = _text((THRESHOLD, 0.5), (["name"], AWKWARD))
    assert text == (
        '[{"path":["name"],"value":"-x it\'s $HOME `id` é"},'
        '{"path":["postprocess","target_args","score_threshold"],"value":0.5}]'
    )
    assert "\\" not in text and " " not in text.replace(AWKWARD, "")
    assert config_overrides.parse(text) == (
        Override(("name",), AWKWARD),
        Override(tuple(THRESHOLD), 0.5),
    )
    assert config_overrides.parse("") == () and _text() == ""


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ('[{"value": 0.5, "path": ["a"]}]', 'Write it as: [{"path":["a"],"value":0.5}]'),
        ('[{"path":["b"],"value":1},{"path":["a"],"value":1}]', "canonical form"),
        ("{}", "non-empty JSON list"),
        ("[]", "non-empty JSON list"),
        ("not json", "is not JSON"),
        ('[{"path":["a"]}]', "exactly path and value"),
        ('[{"path":[],"value":1}]', "1 to 16 keys"),
        ('[{"path":["a/b"],"value":1}]', "every key of path"),
        ('[{"path":["a"],"value":{"b":1}}]', "a number, true, false, text"),
        ('[{"path":["a"],"value":"see /etc"}]', "holds no path"),
        ('[{"path":["a"],"value":1},{"path":["a"],"value":2}]', "given twice"),
        ('[{"path":["a"],"value":1},{"path":["a","b"],"value":2}]', "inside a"),
        ('[{"path":["a"],"value":"say \\"hi\\""}]', "no double quote"),
        ("[" + ",".join(['{"path":["a"],"value":1}'] * 65) + "]", "at most 64"),
        ('[{"path":["a"],"value":"' + "x" * 2100 + '"}]', "over the limit of 2048"),
    ],
)
def test_a_value_outside_the_format_is_refused_with_what_to_write(text: str, message: str) -> None:
    with pytest.raises(OverridesError) as refused:
        config_overrides.parse(text)
    assert message in str(refused.value)


def _rows_text(case: dict[str, Any]) -> str:
    """The rows of a shared case as one JSON list, each value as the case spells it."""
    rows = [f'{{"path":{json.dumps(row["path"])},"value":{row["value"]}}}' for row in case["rows"]]
    return f"[{','.join(rows)}]"


@pytest.mark.parametrize("case", VECTORS["texts"], ids=lambda case: case["name"])
def test_the_shared_cases_have_this_canonical_text(case: dict[str, Any]) -> None:
    text = config_overrides.canonical(
        [Override(tuple(row["path"]), row["value"]) for row in json.loads(_rows_text(case))]
    )
    assert text == case["text"]
    assert config_overrides.canonical(config_overrides.parse(text)) == text


@pytest.mark.parametrize("case", VECTORS["refused"], ids=lambda case: case["name"])
def test_the_shared_refusals_are_refused_here_too(case: dict[str, Any]) -> None:
    with pytest.raises(OverridesError) as refused:
        config_overrides.parse(_rows_text(case))
    assert case["cli"] in str(refused.value)


@pytest.mark.parametrize("case", VECTORS["diff"], ids=lambda case: case["name"])
def test_the_shared_diffs_have_these_lines_and_this_answer(case: dict[str, Any]) -> None:
    answer = json.loads(case["answer"])
    diff = config_overrides.Diff(
        answer["config"],
        answer["base_sha256"],
        tuple(
            config_overrides.DiffRow(tuple(row["path"]), row["base"], row["value"])
            for row in answer["overrides"]
        ),
    )
    assert config_overrides.diff_lines(diff) == case["lines"]
    printed = json.dumps(config_overrides.diff_json(diff), indent=2, sort_keys=True)
    assert printed == case["answer"]


def test_a_whole_number_that_no_float_holds_is_text_here_and_refused_by_the_app() -> None:
    """The one text the two sides treat differently (overridesText.test.ts has the app's
    half): Python's whole numbers have no upper limit, the app takes what a float holds."""
    beyond = 10**309
    text = config_overrides.canonical([Override(("a",), beyond)])
    assert text == f'[{{"path":["a"],"value":{beyond}}}]'
    assert config_overrides.parse(text) == (Override(("a",), beyond),)


def test_the_app_holds_a_name_and_a_text_to_the_formats_own_rules() -> None:
    root = Path(__file__).resolve().parents[1]
    app = (root / "web/src/desktop/overridesText.ts").read_text(encoding="utf-8")
    schema = json.loads((root / "docs/spec/repro-card-v2.schema.json").read_text(encoding="utf-8"))
    rules = schema["$defs"]
    assert rules["value"]["pattern"] == rules["label"]["pattern"]
    for name, rule in (("NAME_PATTERN", "name"), ("TEXT_PATTERN", "value")):
        assert f"{name} = String.raw`{rules[rule]['pattern']}`;" in app, name
    for name in ("MAX_OVERRIDES", "MAX_TEXT", "MAX_DEPTH"):
        assert f"{name} = {getattr(config_overrides, name)};" in app, name


def test_check_options_holds_the_option_to_the_format() -> None:
    manifest = load_manifest(OPENCOOD)
    spec = select_model(manifest, "cobevt-lidar-v2xset")
    text = _text((THRESHOLD, 0.5))
    assert check_options(spec, {"config_overrides": text})["config_overrides"] == text
    assert check_options(spec, {})["config_overrides"] == ""
    with pytest.raises(ModelSpecError, match="option config_overrides: .*canonical form"):
        check_options(spec, {"config_overrides": '[{"path": ["a"], "value": 1}]'})


def _fake_manifest(tmp_path: Path, *, option: object = None, command: bool = True) -> Path:
    """The fake plugin with a config_overrides option (``option`` replaces its declaration)
    and the command that checks overrides; the fake worker ignores the option."""
    folder = tmp_path / "fake-plugin"
    shutil.copytree(FAKE.parent, folder)
    payload: dict[str, Any] = yaml.safe_load(FAKE.read_text(encoding="utf-8"))
    declared = {"type": "str", "default": ""} if option is None else option
    for model in payload["models"].values():
        model["options"]["config_overrides"] = declared
    if command:
        payload["commands"]["config_overrides"] = ["{python}", "{plugin_dir}/check.py"]
    path = folder / "model.yaml"
    path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    return path


@pytest.mark.parametrize(
    ("option", "command", "message"),
    [
        ({"type": "int", "default": 0}, True, "declare it as type str"),
        ({"type": "str", "default": "[]"}, True, 'default ""'),
        (None, False, "required when a model declares"),
    ],
)
def test_the_manifest_declares_the_option_and_the_command_together(
    tmp_path: Path, option: object, command: bool, message: str
) -> None:
    with pytest.raises(ModelSpecError, match=message):
        load_manifest(_fake_manifest(tmp_path, option=option, command=command))


def test_a_command_without_the_option_is_a_manifest_error(tmp_path: Path) -> None:
    path = _fake_manifest(tmp_path)
    payload: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    for model in payload["models"].values():
        del model["options"]["config_overrides"]
    path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    with pytest.raises(ModelSpecError, match="no model declares the option"):
        load_manifest(path)


# -- coperceive model overrides: the plugin reads the checkpoint's own config -------------


@pytest.fixture
def opencood(tmp_path: Path) -> tuple[Path, Path]:
    """A copy of the OpenCOOD plugin that runs in this interpreter, and a synthetic archive
    under a folder with a space (a job stages it, so its own name is a plain shell word)."""
    manifest = copy_plugin_for_tests(tmp_path)
    (tmp_path / "ckpt dir").mkdir()
    return manifest, write_checkpoint(tmp_path / "ckpt dir" / "cobevt.zip")


def _overrides_argv(manifest: Path, checkpoint: Path, text: str, *extra: str) -> list[str]:
    return [
        "model",
        "overrides",
        "--manifest",
        str(manifest),
        "--model",
        "cobevt-lidar-v2xset",
        "--option",
        f"checkpoint={checkpoint}",
        "--option",
        f"config_overrides={text}",
        *extra,
    ]


def test_model_overrides_prints_each_base_value_beside_its_override(
    opencood: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    manifest, checkpoint = opencood
    text = _text((THRESHOLD, 0.5), (["name"], AWKWARD), (["train_params", "max_cav"], 3))
    main(_overrides_argv(manifest, checkpoint, text))
    digest = hashlib.sha256(config_bytes()).hexdigest()
    assert capsys.readouterr().out.splitlines() == [
        "config overrides, checked against the checkpoint's own config (cobevt.zip: "
        f"cobevt-lidar/config.yaml, sha256 {digest}):",
        f'  name: "fake-cobevt" -> "{AWKWARD}"',
        "  postprocess.target_args.score_threshold: 0.2 -> 0.5",
        "  train_params.max_cav: 5 -> 3",
        "  checked again when the job loads the model: a value that the config's own parser "
        "computes is refused then",
    ]
    main(_overrides_argv(manifest, checkpoint, _text((THRESHOLD, 1)), "--json"))
    document = json.loads(capsys.readouterr().out)
    assert document["base_sha256"] == digest
    assert document["overrides"] == [{"path": THRESHOLD, "base": 0.2, "value": 1}]


@pytest.mark.parametrize(
    ("rows", "message"),
    [
        ([(["postprocess", "core_method"], "Other")], "names code"),
        ([(["yaml_parser"], "load_other_params")], "parser function"),
        ([(["wild_setting", "async"], True)], "never applied"),
        ([(["postprocess", "target_args", "missing"], 1.0)], "names a key the config does not"),
        ([(["nowhere", "key"], 1)], "the config has no nowhere"),
        ([(["train_params", "max_cav"], 2.5)], "is a whole number in the config"),
        ([(THRESHOLD, True)], "is a number in the config"),
        ([(["postprocess"], 1)], "is a section, not a value"),
        ([(["preprocess", "args", "voxel_size"], [0.2, 0.2])], "a list of 3 values"),
    ],
)
def test_model_overrides_refuses_what_the_config_cannot_take(
    opencood: tuple[Path, Path],
    capsys: pytest.CaptureFixture[str],
    rows: list[tuple[list[str], object]],
    message: str,
) -> None:
    manifest, checkpoint = opencood
    with pytest.raises(SystemExit) as stopped:
        main(_overrides_argv(manifest, checkpoint, _text(*rows)))
    assert stopped.value.code == 1
    error = capsys.readouterr().err
    assert error.startswith("The plugin refused the config overrides: ") and message in error


def test_every_refused_override_is_named_at_once_and_the_option_conflict_too(
    opencood: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    manifest, checkpoint = opencood
    text = _text((["postprocess", "core_method"], "X"), (["train_params", "max_cav"], "5"))
    with pytest.raises(SystemExit):
        main(_overrides_argv(manifest, checkpoint, text))
    error = capsys.readouterr().err
    assert "postprocess.core_method names code" in error and "train_params.max_cav is" in error
    with pytest.raises(SystemExit):
        main(
            _overrides_argv(
                manifest, checkpoint, _text((THRESHOLD, 0.4)), "--option", "score_threshold=0.3"
            )
        )
    assert "set by the option score_threshold too" in capsys.readouterr().err


def test_a_relative_checkpoint_is_read_where_the_command_was_started(
    tmp_path: Path,
    opencood: tuple[Path, Path],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The check runs in a temporary folder, so the checkpoint is made absolute first, as
    ``model run`` does; ``experiment plan`` binds it the same way."""
    manifest, checkpoint = opencood
    monkeypatch.chdir(checkpoint.parent)
    relative = Path(checkpoint.name)
    main(_overrides_argv(manifest, relative, _text((THRESHOLD, 0.5))))
    assert "  postprocess.target_args.score_threshold: 0.2 -> 0.5" in capsys.readouterr().out
    experiment = _opencood_experiment([{"path": THRESHOLD, "value": 0.5}])
    main(_plan(tmp_path, manifest, relative, experiment))
    assert "  postprocess.target_args.score_threshold: 0.2 -> 0.5\n" in capsys.readouterr().out


def test_training_refuses_config_overrides_and_names_its_own_overrides(tmp_path: Path) -> None:
    """Every OpenCOOD model declares the option, and the training entry never reads it: a
    training request with it is refused, not started without it."""
    manifest = load_manifest(OPENCOOD)
    spec = select_model(manifest, "cobevt-lidar-v2xset")
    config = tmp_path / "hypes.yaml"
    config.write_text("name: synthetic\n", encoding="utf-8")
    for name in ("train", "validate"):
        (tmp_path / name).mkdir()
    request = TrainRequest(
        out_root=tmp_path / "runs",
        run_id="t1",
        config=config,
        train_root=tmp_path / "train",
        validate_root=tmp_path / "validate",
        options={"config_overrides": _text((THRESHOLD, 0.5))},
    )
    with pytest.raises(TrainError, match=r"training does not apply it.*--override SECTION\.KEY"):
        check_request(manifest, spec, request)
    assert check_request(manifest, spec, replace(request, options={"config_overrides": ""}))


def test_a_model_without_the_option_takes_no_overrides(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit):
        main(["model", "overrides", "--manifest", str(FAKE), "--model", "default"])
    assert "takes no config overrides" in capsys.readouterr().err


# -- experiment plan: checked before anything is written, then model run's own job -------


def _opencood_experiment(
    overrides: Sequence[Mapping[str, object]], base_sha256: str | None = None
) -> dict[str, object]:
    """A synthetic experiment of the OpenCOOD plugin's CoBEVT entry on the one scene."""
    body: dict[str, object] = {
        "dataset": {"id": None, "version": None, "manifest_sha256": None, "adapter": None},
        "split": {
            "name": "test",
            "scene_count": 1,
            "scene_ids": ["coop"],
            "scene_ids_sha256": scene_ids_sha256(["coop"]),
            "listing_sha256": None,
        },
        "model": {
            "plugin": "opencood",
            "plugin_version": "0.1.0",
            "key": "cobevt-lidar-v2xset",
            "manifest_sha256": None,
            "code": None,
        },
        "checkpoint": {"file_name": None, "sha256": None, "md5": None, "size_bytes": None},
        "config": {"base_sha256": base_sha256, "overrides": list(overrides)},
        "eval": {"preset": None, "protocol": None, "config_sha256": None},
        "fault": None,
        "seeds": {"fault": None, "model": None},
    }
    return {**body, "id": experiment_id(body)}


def _site(tmp_path: Path) -> dict[str, Path]:
    scenes = tmp_path / "scenes"
    write_scene(replace(cooperative_scene(), scene_id="coop"), scenes / "coop")
    return {"scenes": scenes, "out": tmp_path / "out", "logs": tmp_path / "logs"}


def _plan(
    tmp_path: Path, manifest: Path, checkpoint: Path, experiment: dict[str, object], *extra: str
) -> list[str]:
    site = _site(tmp_path)
    path = tmp_path / "experiment.json"
    path.write_text(json.dumps(experiment), encoding="utf-8")
    return [
        "experiment",
        "plan",
        str(path),
        f"--bind=manifest={manifest}",
        f"--bind=scenes={site['scenes']}",
        f"--bind=out={site['out']}",
        f"--bind=logs={site['logs']}",
        f"--bind=results={tmp_path / 'results'}",
        f"--bind=option-checkpoint={checkpoint}",
        "--run-id=r1",
        "--slurm-partition=test-partition",
        f"--slurm-scratch-template={SCRATCH}",
        *extra,
    ]


def test_experiment_plan_shows_the_diff_and_writes_model_runs_job(
    tmp_path: Path, opencood: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    manifest, checkpoint = opencood
    rows = [{"path": THRESHOLD, "value": 0.5}, {"path": ["name"], "value": AWKWARD}]
    main(_plan(tmp_path, manifest, checkpoint, _opencood_experiment(rows)))
    printed = capsys.readouterr().out
    assert "  postprocess.target_args.score_threshold: 0.2 -> 0.5\n" in printed
    text = _text((THRESHOLD, 0.5), (["name"], AWKWARD))
    folder = tmp_path / "out" / ".slurm"
    planned = {path.name: path.read_bytes() for path in sorted(folder.iterdir())}
    job = json.loads(planned["r1.job.json"])
    assert {"name": "config_overrides", "value": text} in job["options"]
    shutil.rmtree(folder)
    # The printed model run line, typed again, writes the same files byte for byte.
    line = next(item for item in printed.splitlines() if item.startswith("same job as: "))
    argv = shlex.split(line.removeprefix("same job as: coperceive "))
    assert f"--option=config_overrides={text}" in argv
    main(argv)
    capsys.readouterr()
    assert {path.name: path.read_bytes() for path in sorted(folder.iterdir())} == planned


def test_experiment_plan_refuses_overrides_before_anything_is_written(
    tmp_path: Path, opencood: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    manifest, checkpoint = opencood
    rows = [{"path": ["train_params", "max_cav"], "value": 2.5}]
    with pytest.raises(SystemExit):
        main(_plan(tmp_path, manifest, checkpoint, _opencood_experiment(rows)))
    assert "is a whole number in the config" in capsys.readouterr().err
    assert not (tmp_path / "out" / ".slurm").exists()


def test_experiment_plan_holds_the_base_config_to_its_sha256(
    tmp_path: Path, opencood: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    manifest, checkpoint = opencood
    rows = [{"path": THRESHOLD, "value": 0.5}]
    with pytest.raises(SystemExit):
        main(_plan(tmp_path, manifest, checkpoint, _opencood_experiment(rows, "a" * 64)))
    assert "written for another config" in capsys.readouterr().err
    assert not (tmp_path / "out" / ".slurm").exists()
    digest = hashlib.sha256(config_bytes()).hexdigest()
    main(_plan(tmp_path, manifest, checkpoint, _opencood_experiment([], digest)))
    printed = capsys.readouterr().out
    assert "  none: the run uses the checkpoint's own config\n" in printed
    assert "config_overrides" not in (tmp_path / "out" / ".slurm" / "r1.sbatch").read_text(
        encoding="utf-8"
    )


def test_a_packaged_training_takes_overrides_against_the_config_it_trained_with(
    tmp_path: Path, opencood: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    """``model package`` puts the run folder's config.yaml, as the plugin's training entry
    wrote it, into the archive. ``model overrides`` and ``experiment plan`` read that file, so
    the base values are the training's own, its overrides included, and ``config.base_sha256``
    is the sha256 the package's provenance file gives for it."""
    manifest, _checkpoint = opencood
    hypes = fake_config()
    hypes["train_params"].update(epoches=1, batch_size=2)
    own = tmp_path / "train.yaml"
    own.write_bytes(config_bytes(hypes))
    run = tmp_path / "runs" / "r1"
    run.mkdir(parents=True)
    load("opencood_train").prepare(
        argparse.Namespace(
            run_dir=str(run),
            config=str(own),
            train_root="train",
            validate_root="validate",
            epochs=None,
            override=["train_params.max_cav=4"],
            resume_from=None,
            trust_pickle="false",
        )
    )
    with zipfile.ZipFile(run / "net_epoch1.pth", "w") as weights:
        weights.writestr("archive/data.pkl", b"synthetic; nothing here loads it")
    main(
        [
            *("model", "package", "--manifest", str(manifest), "--out", str(tmp_path / "runs")),
            *("--run-id", "r1", "--checkpoint", "net_epoch1.pth", "--to", str(tmp_path / "packed")),
        ]
    )
    capsys.readouterr()
    archive = tmp_path / "packed" / "r1-net_epoch1.zip"
    provenance = json.loads(archive.with_suffix(".provenance.json").read_text(encoding="utf-8"))
    digest = provenance["files"][0]["sha256"]
    assert digest == hashlib.sha256((run / "config.yaml").read_bytes()).hexdigest()
    max_cav = ["train_params", "max_cav"]
    main(_overrides_argv(manifest, archive, _text((THRESHOLD, 0.5), (max_cav, 3))))
    shown = capsys.readouterr().out.splitlines()
    assert shown[0].endswith(f"(r1-net_epoch1.zip: config.yaml, sha256 {digest}):")
    assert shown[1:3] == [
        "  postprocess.target_args.score_threshold: 0.2 -> 0.5",
        "  train_params.max_cav: 4 -> 3",
    ]
    rows = [{"path": max_cav, "value": 3}]
    main(_plan(tmp_path, manifest, archive, _opencood_experiment(rows, digest)))
    printed = capsys.readouterr().out
    assert "note: checkpoint r1-net_epoch1.zip was packaged from training run r1" in printed
    assert "\n  train_params.max_cav: 4 -> 3\n" in printed


def test_the_option_comes_from_the_experiment_file_only(
    tmp_path: Path, opencood: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    manifest, checkpoint = opencood
    text = _text((THRESHOLD, 0.5))
    with pytest.raises(SystemExit):
        main(
            _plan(
                tmp_path,
                manifest,
                checkpoint,
                _opencood_experiment([]),
                f"--option=config_overrides={text}",
            )
        )
    assert "comes from the experiment file's config.overrides" in capsys.readouterr().err


# -- experiment grid: every cell carries them, checked per model -----------------------------


SECOND = "fcooper-lidar-opv2v"


def _grid(
    tmp_path: Path,
    manifest: Path,
    axes: list[dict[str, object]],
    experiment: dict[str, object],
    *extra: str,
) -> list[str]:
    site = _site(tmp_path)
    path = tmp_path / "grid.json"
    document = {
        "format": "coperceive-experiment-grid",
        "format_version": 1,
        "experiment": experiment,
        "axes": axes,
    }
    path.write_text(json.dumps(document), encoding="utf-8")
    return [
        "experiment",
        "grid",
        str(path),
        f"--bind=manifest={manifest}",
        f"--bind=scenes={site['scenes']}",
        f"--bind=out={site['out']}",
        f"--bind=logs={site['logs']}",
        f"--bind=results={tmp_path / 'results'}",
        "--run-id=g1",
        "--slurm-partition=test-partition",
        f"--slurm-scratch-template={SCRATCH}",
        *extra,
    ]


def _second_checkpoint(tmp_path: Path, target_args: dict[str, object]) -> Path:
    config = fake_config()
    config["postprocess"]["target_args"] = target_args
    return write_checkpoint(tmp_path / "ckpt dir" / "fcooper.zip", config=config)


def _model_axis(tmp_path: Path, opencood: tuple[Path, Path], second: Path) -> list[str]:
    manifest, checkpoint = opencood
    axes: list[dict[str, object]] = [
        {"name": "model", "values": ["cobevt-lidar-v2xset", SECOND]},
        {"name": "max_agents", "values": [2, 3]},
    ]
    return _grid(
        tmp_path,
        manifest,
        axes,
        _opencood_experiment([{"path": THRESHOLD, "value": 0.5}]),
        f"--checkpoint=cobevt-lidar-v2xset={checkpoint}",
        f"--checkpoint={SECOND}={second}",
    )


def test_every_cell_of_a_grid_carries_the_overrides_checked_once_per_model(
    tmp_path: Path, opencood: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    second = _second_checkpoint(tmp_path, {"score_threshold": 0.3})
    main(_model_axis(tmp_path, opencood, second))
    printed = capsys.readouterr().out
    # Four cells, two models: one check each, against that model's own checkpoint.
    assert printed.count("config overrides, checked against the checkpoint's own config") == 2
    first_diff, second_diff = printed.split("\nmodel cobevt-lidar-v2xset:\n")[1].split(
        f"\nmodel {SECOND}:\n"
    )
    assert "  postprocess.target_args.score_threshold: 0.2 -> 0.5\n" in first_diff
    assert "  postprocess.target_args.score_threshold: 0.3 -> 0.5\n" in second_diff
    out = tmp_path / "out"
    script = (out / ".slurm" / "g1.array.sbatch").read_text(encoding="utf-8")
    option = shlex.quote(f"config_overrides={_text((THRESHOLD, 0.5))}")
    assert script.count(f"--option {option}") == 1  # the run line every task shares
    record = json.loads((out / "g1.grid.json").read_text(encoding="utf-8"))
    rows = [cell["experiment"]["config"]["overrides"] for cell in record["cells"]]
    assert rows == [[{"path": THRESHOLD, "value": 0.5}]] * 4


def test_a_grid_model_whose_config_cannot_take_the_overrides_is_refused_by_name(
    tmp_path: Path, opencood: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    second = _second_checkpoint(tmp_path, {"another_key": 0.3})
    with pytest.raises(SystemExit):
        main(_model_axis(tmp_path, opencood, second))
    error = capsys.readouterr().err
    assert f"Model {SECOND}: The plugin refused the config overrides: " in error
    assert "names a key the config does not have" in error
    assert not (tmp_path / "out").exists()


def test_a_grid_holds_the_base_config_to_its_sha256(
    tmp_path: Path, opencood: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    manifest, checkpoint = opencood
    experiment = _opencood_experiment([{"path": THRESHOLD, "value": 0.5}], "a" * 64)
    axes: list[dict[str, object]] = [{"name": "max_agents", "values": [2, 3]}]
    bind = f"--bind=option-checkpoint={checkpoint}"
    with pytest.raises(SystemExit):
        main(_grid(tmp_path, manifest, axes, experiment, bind))
    assert "written for another config" in capsys.readouterr().err
    assert not (tmp_path / "out").exists()


# -- what a run records, and the cache key ---------------------------------------------------


def test_an_overridden_run_never_reuses_a_cache_without_its_overrides(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    manifest = _fake_manifest(tmp_path)
    scenes = _site(tmp_path)["scenes"]
    out = tmp_path / "out"

    def run(*option: str) -> dict[str, Any]:
        main(
            [
                *("model", "run", "--manifest", str(manifest), "--scenes", str(scenes)),
                *("--out", str(out), "--run-id", "r", "--model", "default", "--force"),
                *[word for item in option for word in ("--option", item)],
            ]
        )
        capsys.readouterr()
        meta = json.loads((out / "r" / "run.json").read_text(encoding="utf-8"))
        return meta["provenance"]

    text = _text((["a", "b"], 2))
    assert run()["cache_hits"] == 0
    assert run()["cache_hits"] == 1
    overridden = run(f"config_overrides={text}")
    assert overridden["cache_hits"] == 0 and overridden["frames_run"] > 0
    assert overridden["options"]["config_overrides"] == text
    assert run(f"config_overrides={text}")["cache_hits"] == 1


def test_a_finished_run_id_goes_on_with_the_same_overrides_only(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Asked for again, here or as a job: the same overrides are the same request, so a finished
    scene is skipped. None, another value or ``1`` for ``1.0`` is another one: it is refused with
    both texts, and no file changes."""
    site = _site(tmp_path)
    argv = ["model", "run", "--manifest", str(_fake_manifest(tmp_path)), "--run-id", "r"]
    argv += ["--scenes", str(site["scenes"]), "--out", str(site["out"]), "--model", "default"]
    slurm = ["--slurm", "--slurm-partition", "test-partition", "--slurm-scratch-template", SCRATCH]
    slurm += ["--slurm-logs", str(site["logs"]), "--slurm-results", str(tmp_path / "results")]
    text = _text((THRESHOLD, 1.0))
    same = ["--option", f"config_overrides={text}"]
    main([*argv, *same])
    capsys.readouterr()
    with pytest.raises(SystemExit) as finished:
        main([*argv, *same])
    assert finished.value.code == 1
    assert "run 'r' already has every selected scene; use --force" in capsys.readouterr().err
    meta = json.loads((site["out"] / "r" / "run.json").read_text(encoding="utf-8"))
    assert meta["provenance"]["completed_scenes"] == ["coop"]
    assert meta["provenance"]["frames_run"] == 0, "the finished scene is skipped"

    def files() -> dict[Path, bytes]:
        return {path: path.read_bytes() for path in site["out"].rglob("*") if path.is_file()}

    before = files()
    for other in ("", _text((THRESHOLD, 0.5)), _text((THRESHOLD, 1))):
        option = ("--option", f"config_overrides={other}") if other else ()
        for job in ((), tuple(slurm)):
            capsys.readouterr()
            with pytest.raises(SystemExit) as stopped:
                main([*argv, *option, *job])
            assert stopped.value.code == 1
            error = capsys.readouterr().err
            assert f"was written with --option config_overrides={text}, and this run" in error
            assert f"is asked with --option config_overrides={other}. " in error
            assert files() == before
    main([*argv, *same, *slurm])
    assert (site["out"] / ".slurm" / "r.sbatch").is_file()


@pytest.fixture
def fixed_runtime_markers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the account, host and home the exporter's scrubber and leak scan read."""
    monkeypatch.setattr(getpass, "getuser", lambda: "zz9999")
    monkeypatch.setattr(socket, "gethostname", lambda: "node042.cluster.example")
    monkeypatch.setattr(socket, "getfqdn", lambda: "node042.cluster.example")
    monkeypatch.setattr(Path, "home", staticmethod(lambda: Path("/home/zz9999")))
    monkeypatch.setenv("USER", "zz9999")
    monkeypatch.setenv("LOGNAME", "zz9999")
    for name in ("SLURM_JOB_ID", "CUDA_VISIBLE_DEVICES"):
        monkeypatch.delenv(name, raising=False)


@pytest.mark.usefixtures("fixed_runtime_markers")
def test_a_capsule_of_an_overridden_run_records_its_overrides(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Planned, run and scored with the fake plugin, then exported: the experiment states the
    run's overrides and the job carries the same text, so a rerun applies them."""
    manifest = _fake_manifest(tmp_path)
    scenes = _site(tmp_path)["scenes"]
    predictions = tmp_path / "predictions"
    text = _text((THRESHOLD, 0.5), (["name"], AWKWARD))
    common = [
        *("model", "run", "--manifest", str(manifest), "--scenes", str(scenes)),
        *("--out", str(predictions), "--run-id", "r", "--model", "default"),
        *("--option", f"config_overrides={text}"),
    ]
    main(
        [
            *common,
            *("--slurm", "--slurm-partition", "test-partition"),
            *("--slurm-python", "/opt/venv/bin/python"),
            *("--slurm-logs", str(tmp_path / "logs"), "--slurm-results", str(tmp_path / "results")),
            *("--slurm-scratch-template", SCRATCH),
        ]
    )
    main([*common, "--evaluate"])
    out = tmp_path / "capsule.json"
    main(
        [
            *("repro", "export", "r", "--capsule", "--root", str(scenes)),
            *("--predictions", str(predictions), "--out", str(out)),
        ]
    )
    capsys.readouterr()
    card: dict[str, Any] = json.loads(out.read_text(encoding="utf-8"))
    assert card["experiment"]["config"]["overrides"] == [
        {"path": ["name"], "value": AWKWARD},
        {"path": THRESHOLD, "value": 0.5},
    ]
    assert {"name": "config_overrides", "value": text} in card["job"]["options"]
    assert check_card(card) == []


def _disagreements(card: Mapping[str, object]) -> list[str]:
    return [problem for problem in capsule_problems(card) if "config_overrides" in problem]


def test_the_capsule_check_holds_the_job_and_the_experiment_to_the_same_overrides() -> None:
    card = capsule()
    rows = card["experiment"]["config"]["overrides"]
    assert rows and check_card(card) == []
    option = next(row for row in card["job"]["options"] if row["name"] == "config_overrides")
    assert option["value"] == overrides_text(rows)
    # The experiment states overrides that the job would not apply.
    card["job"]["options"].remove(option)
    (problem,) = _disagreements(card)
    assert "job.options has no config_overrides option" in problem
    # The job carries other overrides than the experiment states, or some it does not state.
    card["job"]["options"].append({"name": "config_overrides", "value": _text((["a"], 1))})
    (problem,) = _disagreements(card)
    assert problem.startswith("job.options config_overrides is")
    card["experiment"]["config"]["overrides"] = []
    (problem,) = _disagreements(card)
    assert problem.startswith("job.options config_overrides is")
    # No overrides on either side, with or without the option's empty default.
    option["value"] = ""
    card["job"]["options"][-1] = option
    assert _disagreements(card) == []
    card["job"]["options"].remove(option)
    assert _disagreements(card) == []
