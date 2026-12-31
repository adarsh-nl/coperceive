# SPDX-License-Identifier: Apache-2.0
"""The OpenCOOD plugin's registered models: the manifest entries, the worker that serves
whatever the manifest lists, the member hints of a two-model archive, the refusal of a model
that predicts no 3D boxes, text that a model prints, and ``model list``.

Everything here is synthetic. The archives are built by the tests from a few bytes and a
tiny config; no file, name or number comes from a real checkpoint except the member paths
the manifest itself states as defaults, which the tests read from the manifest.
"""

from __future__ import annotations

import hashlib
import io
import json
import types
import zipfile
from dataclasses import replace
from importlib import metadata
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from coperceive.adapters.spec import builtin_manifest_names
from coperceive.cli import main
from coperceive.evaluation.predictions import read_boxes, read_run_meta
from coperceive.models import registry
from coperceive.models.batch import RunOptions
from coperceive.models.protocol import Configured, Hello, Result, decode
from coperceive.models.slurm import plan_sbatch
from coperceive.models.spec import (
    ModelSpecError,
    check_options,
    load_manifest,
    manifest_sha256,
    select_model,
)
from coperceive.store import write_scene

from tests.cooperative import cooperative_scene
from tests.opencood_plugin import (
    MANIFEST,
    config_bytes,
    copy_plugin_for_tests,
    fake_config,
    load,
    torch_weights_bytes,
)

# The registered models, in the ship order of docs/design/opencood-zoo.md, with what that
# note's strict-load review states for each: train set, fusion kind, OpenCOOD model name,
# and the training-noise record (both switches off, or no noise block in the config). The
# model names of the two PointPillar baselines and "intermediate" for attentive fusion are
# not in the note's text; they were read from the archives when each entry was loaded
# through the plugin (docs/models/opencood.md). This table holds the manifest to them. For
# the two models trained with noise it has every value a run of theirs records.
NoiseRecord = dict[str, bool | int | float | str]
SWITCHES_OFF: NoiseRecord = {"async": False, "loc_err": False}
SIMULATED_NOISE: NoiseRecord = {
    "async": True,
    "async_mode": "sim",
    "async_overhead": 100,
    "loc_err": True,
    "xyz_std": 0.2,
    "ryp_std": 0.2,
}
REGISTERED: dict[str, tuple[str, str, str, NoiseRecord | None]] = {
    "cobevt-lidar-v2xset": ("v2xset", "intermediate", "point_pillar_cobevt", SWITCHES_OFF),
    "cobevt-lidar-opv2v-compressed": ("opv2v", "intermediate", "point_pillar_cobevt", SWITCHES_OFF),
    "cobevt-lidar-opv2v": ("opv2v", "intermediate", "point_pillar_cobevt", SWITCHES_OFF),
    "fcooper-lidar-opv2v": ("opv2v", "intermediate", "point_pillar_fcooper", None),
    "pointpillar-attentive-lidar-opv2v": (
        "opv2v",
        "intermediate",
        "point_pillar_intermediate",
        None,
    ),
    "pointpillar-early-lidar-opv2v": ("opv2v", "early", "point_pillar", None),
    "pointpillar-attentive-lidar-opv2v-compressed": (
        "opv2v",
        "intermediate",
        "point_pillar_intermediate",
        None,
    ),
    "v2vnet-lidar-opv2v": ("opv2v", "intermediate", "point_pillar_v2vnet", None),
    "voxelnet-attentive-lidar-opv2v": ("opv2v", "intermediate", "voxel_net_intermediate", None),
    "voxelnet-attentive-lidar-opv2v-compressed": (
        "opv2v",
        "intermediate",
        "voxel_net_intermediate",
        None,
    ),
    "voxelnet-early-lidar-opv2v": ("opv2v", "early", "voxel_net", None),
    "where2comm-lidar-v2xset": (
        "v2xset",
        "intermediate",
        "point_pillar_where2comm",
        {**SIMULATED_NOISE, "seed": 20},
    ),
    "v2xvit-lidar-v2xset": (
        "v2xset",
        "intermediate",
        "point_pillar_transformer",
        {**SIMULATED_NOISE, "seed": 25},
    ),
}
SHIPPED_FIRST = "cobevt-lidar-v2xset"
TWO_MODEL_ARCHIVE = "pointpillar-attentive-lidar-opv2v"
# The entries whose archive holds two models, as (without, with feature compression).
ARCHIVE_PAIRS = (
    (TWO_MODEL_ARCHIVE, "pointpillar-attentive-lidar-opv2v-compressed"),
    ("voxelnet-attentive-lidar-opv2v", "voxelnet-attentive-lidar-opv2v-compressed"),
)
HINTED = [key for pair in ARCHIVE_PAIRS for key in pair]
SCENE_ID = "coop"
RUN_ID = "opencood-zoo"


# -- the manifest entries ----------------------------------------------------------------------


def test_the_manifest_registers_the_shipped_batches_in_ship_order() -> None:
    manifest = load_manifest(MANIFEST)
    assert list(manifest.models) == list(REGISTERED)
    # The entry that shipped first is still first and keeps its key.
    assert next(iter(manifest.models)) == SHIPPED_FIRST


@pytest.mark.parametrize("key", list(REGISTERED))
def test_each_entry_states_its_dataset_fusion_method_and_noise(key: str) -> None:
    spec = load_manifest(MANIFEST).models[key]
    dataset, fusion, method, noise = REGISTERED[key]
    zoo = spec.zoo
    assert zoo is not None, key
    assert (zoo.dataset, zoo.fusion, zoo.method) == (dataset, fusion, method)
    # The dataset is named as its built-in adapter is, so a chooser can join the two.
    assert zoo.dataset in builtin_manifest_names()
    assert zoo.trained_with_noise == noise
    assert zoo.title and zoo.title != key
    assert spec.inputs.modalities == ("lidar",)
    description = spec.description or ""
    assert description
    if key != SHIPPED_FIRST:
        # A new entry says what has not been checked, in the text `model inspect` prints.
        assert "strict-load review" in description and "unverified" in description


def test_no_entry_claims_a_fusion_the_plugin_cannot_run() -> None:
    """The engine builds IntermediateFusionDataset or EarlyFusionDataset only."""
    engine = load("engine")
    runnable = {"IntermediateFusionDataset": "intermediate", "EarlyFusionDataset": "early"}
    assert set(engine.SUPPORTED_FUSION) == set(runnable)
    for key, spec in load_manifest(MANIFEST).models.items():
        assert spec.zoo is not None
        assert spec.zoo.fusion in runnable.values(), key


def test_titles_are_unique_so_a_chooser_can_show_them() -> None:
    titles = [spec.zoo.title for spec in load_manifest(MANIFEST).models.values() if spec.zoo]
    assert len(titles) == len(REGISTERED)
    assert len(set(titles)) == len(titles)


def test_every_entry_runs_the_same_way_as_the_first() -> None:
    """Same inputs, outputs, resources and option names: only labels and hints differ."""
    models = load_manifest(MANIFEST).models
    first = models[SHIPPED_FIRST]
    for key, spec in models.items():
        assert spec.inputs == first.inputs, key
        assert spec.resources == first.resources, key
        assert spec.outputs.categories == first.outputs.categories, key
        assert spec.outputs.score_note == first.outputs.score_note, key
        assert spec.outputs.agent == "vehicle", key
        assert [name for name, _ in spec.outputs.sources] == ["fused"], key
        assert list(spec.options) == list(first.options), key
        assert spec.checkpoint is not None and spec.checkpoint.option == "checkpoint", key
        # No entry carries a checkpoint path or weakens a safety default.
        assert spec.options["checkpoint"].default == "", key
        assert spec.options["trust_checkpoint_pickle"].default is False, key
        assert spec.options["allow_partial_weights"].default is False, key
        assert spec.options["max_checkpoint_bytes"] == first.options["max_checkpoint_bytes"], key


def test_the_entries_trained_with_noise_say_so_where_a_chooser_shows_them() -> None:
    """A run of these is noise-free, so its scores are not those of the noisy setting. The
    title is what a chooser shows, and the description is what ``model inspect`` prints."""
    noisy = {key for key, (*_, noise) in REGISTERED.items() if noise and any(noise.values())}
    assert noisy == {"where2comm-lidar-v2xset", "v2xvit-lidar-v2xset"}
    models = load_manifest(MANIFEST).models
    for key in REGISTERED:
        spec = models[key]
        assert spec.zoo is not None
        assert ("trained with simulated noise" in spec.zoo.title) == (key in noisy), key
        if key in noisy:
            assert "evaluates it noise-free" in (spec.description or ""), key
            # The record is what the engine reads from a config with those values: a run
            # reports the same one. A key outside the allow-list would show here.
            config = {"wild_setting": dict(spec.zoo.trained_with_noise or {})}
            assert load("engine").trained_with_noise(config) == spec.zoo.trained_with_noise, key


def test_only_the_entries_of_two_model_archives_have_member_hints() -> None:
    models = load_manifest(MANIFEST).models
    for key, spec in models.items():
        hints = (
            spec.options["checkpoint_config"].default,
            spec.options["checkpoint_weights"].default,
        )
        if key not in HINTED:
            assert hints == ("", ""), key
            continue
        config, weights = cast(tuple[str, str], hints)
        assert config.endswith("/config.yaml") and weights.endswith(".pth")
        # The two members of one model sit in one folder; both are plain relative paths.
        assert config.rsplit("/", 1)[0] == weights.rsplit("/", 1)[0]
        for member in (config, weights):
            assert not member.startswith("/") and ".." not in member.split("/")
            assert "\\" not in member
        # `model inspect` prints descriptions and drops YAML comments, so the option's own
        # description has to say where the default comes from and what to do for an archive
        # that is laid out differently.
        described = spec.options["checkpoint_config"].description or ""
        assert "the config.yaml beside its weights" in described
        assert "the worker's error names the path it missed" in described
    # The two entries of one archive name two different members of it.
    for plain, compressed in ARCHIVE_PAIRS:
        for name in ("checkpoint_config", "checkpoint_weights"):
            first = cast(str, models[plain].options[name].default)
            second = cast(str, models[compressed].options[name].default)
            assert first.split("/")[0] == second.split("/")[0] and first != second


def test_the_manifest_sha_is_of_the_file_as_written() -> None:
    """Anchors and merge keys are resolved when the manifest is read; the provenance hash
    stays the hash of the file's bytes."""
    manifest = load_manifest(MANIFEST)
    assert manifest_sha256(manifest) == hashlib.sha256(MANIFEST.read_bytes()).hexdigest()
    text = MANIFEST.read_text(encoding="utf-8")
    assert "<<: *options" in text and "options: *options" in text


# -- choosing a model --------------------------------------------------------------------------


def test_a_model_key_is_needed_now_that_there_are_several() -> None:
    manifest = load_manifest(MANIFEST)
    with pytest.raises(ModelSpecError) as caught:
        select_model(manifest, None)
    message = str(caught.value)
    assert message.startswith("--model is required; opencood has models: ")
    for key in REGISTERED:
        assert key in message
    for key in REGISTERED:
        assert select_model(manifest, key).key == key


def test_model_run_without_a_model_key_stops_before_anything_runs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    checkpoint = _archive(tmp_path / "any.zip", {"model": _member(fake_config())})
    scenes = _scenes(tmp_path)
    arguments = ["model", "run", "--manifest", str(MANIFEST), "--scenes", str(scenes)]
    arguments += ["--out", str(tmp_path / "predictions"), "--run-id", RUN_ID]
    arguments += ["--option", f"checkpoint={checkpoint}"]
    with pytest.raises(SystemExit) as caught:
        main(arguments)
    assert caught.value.code == 1
    error = capsys.readouterr().err
    assert "--model is required" in error
    assert all(key in error for key in REGISTERED)
    assert not (tmp_path / "predictions").exists()


# -- the worker serves what the manifest lists ---------------------------------------------------


def test_the_worker_reads_its_models_from_the_manifest_beside_it() -> None:
    worker = load("worker")
    assert Path(worker.MANIFEST_PATH) == MANIFEST
    assert worker.manifest_models(str(MANIFEST)) == list(load_manifest(MANIFEST).models)
    assert worker.served_models(SHIPPED_FIRST) == list(REGISTERED)
    assert not hasattr(worker, "MODELS")  # no second list to keep in step


def test_hello_lists_every_registered_model(monkeypatch: pytest.MonkeyPatch) -> None:
    worker = load("worker")
    emitted: list[dict[str, Any]] = []
    monkeypatch.setattr(worker, "_emit", emitted.append)
    key = "fcooper-lidar-opv2v"
    worker.Worker(key, "", worker.served_models(key)).hello()
    assert emitted[0]["type"] == "hello"
    assert emitted[0]["models"] == list(REGISTERED)


def test_the_worker_refuses_a_key_the_manifest_does_not_list(
    capsys: pytest.CaptureFixture[str],
) -> None:
    worker = load("worker")
    with pytest.raises(SystemExit) as caught:
        worker.main(["--model", "not-registered"])
    assert caught.value.code == 2
    error = capsys.readouterr().err
    assert "'not-registered' is not a model of" in error
    assert all(key in error for key in REGISTERED)  # what the caller can pass instead
    # Where a model has to be added: the worker reads that one file name and no other.
    assert "reads only the file named model.yaml in its own folder" in error


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        (None, "Error"),  # no file: FileNotFoundError
        (b"models: [unclosed", "not valid YAML"),
        (b"name: no-models\n", "has no models mapping"),
        (b"- a\n- list\n", "has no models mapping"),
        (b"models: {}\n", "has no models mapping"),
    ],
)
def test_an_unreadable_manifest_leaves_the_one_requested_model(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], content: bytes | None, reason: str
) -> None:
    worker = load("worker")
    path = tmp_path / "model.yaml"
    if content is not None:
        path.write_bytes(content)
    assert worker.served_models("some-key", str(path)) == ["some-key"]
    note = capsys.readouterr().err
    assert reason in note and "serving only 'some-key'" in note
    assert "Install PyYAML" in note and "model.yaml beside worker.py" in note  # what to do


def test_without_pyyaml_the_worker_still_serves_the_requested_model(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    worker = load("worker")

    def no_yaml(path: str) -> list[str]:
        raise ImportError("No module named 'yaml'")

    monkeypatch.setattr(worker, "manifest_models", no_yaml)
    assert worker.served_models(SHIPPED_FIRST) == [SHIPPED_FIRST]
    assert "No module named 'yaml'" in capsys.readouterr().err


def test_a_new_manifest_entry_is_served_without_a_code_change(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A copy of the plugin whose manifest gains one more entry: the unchanged worker says
    hello with it and answers for it (here with its own clean "no checkpoint" skip)."""
    manifest = copy_plugin_for_tests(tmp_path)
    payload = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    added = dict(payload["models"]["fcooper-lidar-opv2v"])
    added["description"] = "an entry added by the test"
    added["zoo"] = {**added["zoo"], "title": "Added by the test", "method": "added_method"}
    payload["models"]["added-by-the-test"] = added
    manifest.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")

    main(["model", "check", "--manifest", str(manifest), "--model", "added-by-the-test"])
    out = capsys.readouterr().out
    assert "check opencood:" in out and " 0 fail" in out
    assert "--option checkpoint=FILE is required" in out
    assert "Traceback" not in out and "hello.models" not in out


# -- synthetic archives -------------------------------------------------------------------------


def _member(config: dict[str, Any], weights: bytes = b"synthetic weights") -> tuple[bytes, bytes]:
    return config_bytes(config), weights


def _archive(path: Path, models: dict[str, tuple[bytes, bytes]], weights: str = "w.pth") -> Path:
    """A zip with one ``<folder>/config.yaml`` and ``<folder>/<weights>`` per entry."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as bundle:
        for folder, (config, payload) in models.items():
            bundle.writestr(f"{folder}/config.yaml", config)
            bundle.writestr(f"{folder}/{weights}", payload)
    path.write_bytes(buffer.getvalue())
    return path


def _hints() -> tuple[str, str]:
    options = load_manifest(MANIFEST).models[TWO_MODEL_ARCHIVE].options
    hints = (options["checkpoint_config"].default, options["checkpoint_weights"].default)
    return cast(tuple[str, str], hints)


def _pair_archive(path: Path, pair: tuple[str, str]) -> Path:
    """One archive with the members both entries of ``pair`` name; each config is called
    after its entry, and so are the weights."""
    models: dict[str, tuple[bytes, bytes]] = {}
    for key in pair:
        options = load_manifest(MANIFEST).models[key].options
        folder, _ = cast(str, options["checkpoint_config"].default).rsplit("/", 1)
        assert options["checkpoint_weights"].default == f"{folder}/latest.pth"
        models[folder] = _member({**fake_config(), "name": key}, key.encode())
    return _archive(path, models, "latest.pth")


def _two_model_archive(path: Path, weights: bytes = b"synthetic weights") -> Path:
    """One archive, two models: the hinted one (plain config) and a sibling whose config
    differs in every way a wrong pick would show (name, model, fusion class, a noise
    block). The two model names are made up."""
    config_hint, weights_hint = _hints()
    folder, weights_name = weights_hint.rsplit("/", 1)
    assert config_hint == f"{folder}/config.yaml"
    hinted: dict[str, Any] = {
        **fake_config(),
        "name": "hinted",
        "model": {"core_method": "hinted_model"},
    }
    sibling: dict[str, Any] = {
        **fake_config(),
        "name": "sibling",
        "model": {"core_method": "sibling_model"},
        "fusion": {"core_method": "EarlyFusionDataset", "args": []},
        "wild_setting": {"async": True, "loc_err": True},
    }
    models = {
        folder: _member(hinted, weights),
        f"{folder}-sibling": _member(sibling, b"sibling weights"),
    }
    return _archive(path, models, weights_name)


def _scenes(tmp_path: Path) -> Path:
    scenes = tmp_path / "scenes"
    write_scene(replace(cooperative_scene(), scene_id=SCENE_ID), scenes / SCENE_ID)
    return scenes


class _RecordingEngine:
    """Stands in for the OpenCOOD engine: keeps what the worker handed it, read while the
    extracted files still exist (the worker removes them once the engine is built)."""

    built: list[_RecordingEngine] = []
    trained_with_noise = None
    com_range = 70.0
    max_cav = 5

    def __init__(self, config_path: str, weights_path: str, **_options: object) -> None:
        self.config = yaml.safe_load(Path(config_path).read_bytes())
        self.weights = Path(weights_path).read_bytes()
        _RecordingEngine.built.append(self)

    def describe(self) -> dict[str, str]:
        # The model name is read by the real engine's own function, so the worker's
        # ``loaded:`` line is checked with what a real run would print for this config.
        model = load("engine").model_name(self.config)
        return {"model": model, "config": str(self.config["name"])}


def _configure(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    key: str,
    given: dict[str, str],
) -> tuple[list[_RecordingEngine], list[dict[str, Any]], list[str]]:
    """One ``configure`` of the real worker for ``key`` with the options the parent would
    send (the manifest's defaults plus ``given``); the engine is the recorder above."""
    worker = load("worker")
    emitted: list[dict[str, Any]] = []
    logged: list[str] = []
    monkeypatch.setattr(worker, "_emit", emitted.append)
    monkeypatch.setattr(worker, "_log", logged.append)
    monkeypatch.setattr(worker.engine, "OpenCOODEngine", _RecordingEngine)
    _RecordingEngine.built = []
    options = check_options(load_manifest(MANIFEST).models[key], given)
    identity = {"qw": 1.0, "qx": 0.0, "qy": 0.0, "qz": 0.0, "tx": 0.0, "ty": 0.0, "tz": 0.0}
    sensor = {"agent_id": "650", "sensor_id": "lidar", "modality": "lidar"}
    worker.Worker(key, "", worker.served_models(key))._configure(  # noqa: SLF001
        {
            "type": "configure",
            "protocol": 1,
            "model": key,
            "scene_id": "synthetic",
            "agents": [{"agent_id": "650", "agent_type": "vehicle"}],
            "source": "fused",
            "options": options,
            "work_dir": str(tmp_path),
            "scene_dir": str(tmp_path),
            "device": "cpu",
            "sensors": [{**sensor, "body_from_sensor": identity}],
            "samples": [],
        }
    )
    return _RecordingEngine.built, emitted, logged


# -- member hints ---------------------------------------------------------------------------------


def test_the_registered_hints_pick_this_models_members_of_a_two_model_archive(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    archive = _two_model_archive(tmp_path / "two-models.zip")
    built, emitted, logged = _configure(
        monkeypatch, tmp_path, TWO_MODEL_ARCHIVE, {"checkpoint": str(archive)}
    )
    kinds = [payload["type"] for payload in emitted if payload["type"] != "progress"]
    assert kinds == ["configured"]
    (engine,) = built
    assert engine.config["name"] == "hinted"
    assert engine.config["fusion"]["core_method"] == "IntermediateFusionDataset"
    assert engine.weights == b"synthetic weights"
    config_hint, weights_hint = _hints()
    used = [line for line in logged if line.startswith("checkpoint ")]
    assert len(used) == 1
    assert f"config {config_hint}, weights {weights_hint}" in used[0]
    # The log names the model the loaded config states, not the key the run was given:
    # this is the line to compare with the entry's ``zoo.method``.
    loaded = [line for line in logged if line.startswith("loaded: ")]
    assert loaded == ["loaded: model=hinted_model, config=hinted"]
    # The extraction is temporary: nothing of the archive stays in the work directory.
    assert [path.name for path in tmp_path.iterdir() if path.is_dir()] == []


@pytest.mark.parametrize("pair", ARCHIVE_PAIRS)
def test_the_two_entries_of_one_archive_each_load_their_own_members(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, pair: tuple[str, str]
) -> None:
    archive = _pair_archive(tmp_path / "pair.zip", pair)
    for key in pair:
        built, _, _ = _configure(monkeypatch, tmp_path, key, {"checkpoint": str(archive)})
        loaded = [(engine.config["name"], engine.weights) for engine in built]
        assert loaded == [(key, key.encode())]


def test_an_archive_with_an_eval_yaml_beside_its_config_needs_no_hint(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The V2VNet archive has both files; the entry gives no member path."""
    archive = _archive(tmp_path / "v2vnet.zip", {"m": _member({**fake_config(), "name": "it"})})
    with zipfile.ZipFile(archive, "a") as bundle:
        bundle.writestr("m/eval.yaml", config_bytes({**fake_config(), "name": "evaluation"}))
    given = {"checkpoint": str(archive)}
    built, _, _ = _configure(monkeypatch, tmp_path, "v2vnet-lidar-opv2v", given)
    assert [engine.config["name"] for engine in built] == ["it"]


def test_a_zip_made_of_a_released_folder_needs_no_hint(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """V2X-ViT is released as a folder. ``zip -j`` puts its two files at the archive's top."""
    archive = tmp_path / "v2x-vit.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("config.yaml", config_bytes({**fake_config(), "name": "it"}))
        bundle.writestr("net_epoch60.pth", b"its weights")
    given = {"checkpoint": str(archive)}
    built, _, _ = _configure(monkeypatch, tmp_path, "v2xvit-lidar-v2xset", given)
    loaded = [(engine.config["name"], engine.weights) for engine in built]
    assert loaded == [("it", b"its weights")]


def test_without_the_hints_a_two_model_archive_is_refused_with_its_candidates(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    archive = _two_model_archive(tmp_path / "two-models.zip")
    config_hint, weights_hint = _hints()
    cleared = {"checkpoint": str(archive), "checkpoint_config": "", "checkpoint_weights": ""}
    for key, given in (
        (TWO_MODEL_ARCHIVE, cleared),  # the hints switched off by hand
        ("fcooper-lidar-opv2v", {"checkpoint": str(archive)}),  # an entry without hints
    ):
        built, emitted, _ = _configure(monkeypatch, tmp_path, key, given)
        assert built == []
        errors = [payload for payload in emitted if payload["type"] == "error"]
        assert len(errors) == 1 and errors[0]["code"] == "configure_failed"
        message = errors[0]["message"]
        assert "2 possible config files" in message
        assert "--option checkpoint_config=<path inside the archive>" in message
        assert config_hint in message and "-sibling/config.yaml" in message
        assert weights_hint not in message  # the config is asked for first


def test_a_hint_that_is_not_in_the_archive_says_so(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A re-packed single-model archive under the two-model entry: the default hint does
    not match, the error names it, and clearing both hints lets discovery find the files."""
    single = _archive(tmp_path / "single.zip", {"only": _member({**fake_config(), "name": "x"})})
    config_hint, _ = _hints()
    built, emitted, _ = _configure(
        monkeypatch, tmp_path, TWO_MODEL_ARCHIVE, {"checkpoint": str(single)}
    )
    assert built == []
    (error,) = [payload for payload in emitted if payload["type"] == "error"]
    assert error["code"] == "configure_failed"
    assert f"config {config_hint!r} is not in the archive" in error["message"]

    cleared = {"checkpoint": str(single), "checkpoint_config": "", "checkpoint_weights": ""}
    built, emitted, _ = _configure(monkeypatch, tmp_path, TWO_MODEL_ARCHIVE, cleared)
    assert [engine.config["name"] for engine in built] == ["x"]
    assert not [payload for payload in emitted if payload["type"] == "error"]


def test_the_two_model_entry_runs_end_to_end_with_the_fake_open_cood(tmp_path: Path) -> None:
    """``model run`` for the entry with hints, through the real runner, worker and engine
    over the stand-in OpenCOOD. Needs torch for the weights file, as the plugin's other
    chain tests do; CI installs it."""
    pytest.importorskip("torch")
    plugin_manifest = copy_plugin_for_tests(tmp_path)
    archive = _two_model_archive(tmp_path / "two-models.zip", torch_weights_bytes())
    scenes = _scenes(tmp_path)
    predictions = tmp_path / "predictions"
    arguments = ["model", "run", "--manifest", str(plugin_manifest), "--scenes", str(scenes)]
    arguments += ["--out", str(predictions), "--run-id", RUN_ID, "--model", TWO_MODEL_ARCHIVE]
    arguments += ["--option", f"checkpoint={archive}"]
    main(arguments)

    rows = read_boxes(predictions, RUN_ID, SCENE_ID)
    assert len(rows) == 1
    assert rows[0].center == pytest.approx((18.0, -2.0, -1.5), abs=1e-9)
    assert rows[0].source == "fused" and rows[0].agent_id == "vehicle"
    provenance = read_run_meta(predictions, RUN_ID).provenance
    assert provenance is not None
    assert provenance["status"] == "complete"
    assert provenance["model"] == TWO_MODEL_ARCHIVE
    config_hint, weights_hint = _hints()
    options = cast(dict[str, object], provenance["options"])
    assert options["checkpoint_config"] == config_hint
    assert options["checkpoint_weights"] == weights_hint
    # The hinted member has no noise block; the sibling has one with both switches on.
    assert provenance["eval_noise"] == "none"
    assert provenance["trained_with_noise"] is None
    log = (predictions / ".work" / RUN_ID / "plugin.log").read_text(encoding="utf-8")
    assert f"config {config_hint}, weights {weights_hint}" in log
    # What was loaded, by the config's own names: the hinted model, not its sibling.
    assert "loaded: model=hinted_model, fusion=IntermediateFusionDataset, " in log
    assert "sibling_model" not in log


def test_the_log_names_the_model_the_loaded_config_states() -> None:
    """``model=`` on the ``loaded:`` line of plugin.log is the config's ``model.core_method``.
    A key is a label, so this is how a run under the wrong key is noticed."""
    engine = load("engine")
    assert engine.model_name({"model": {"core_method": "made_up_model"}}) == "made_up_model"
    # Every registered method is printed as written, so log and ``zoo.method`` compare as text.
    for key, spec in load_manifest(MANIFEST).models.items():
        assert spec.zoo is not None
        config = {"model": {"core_method": spec.zoo.method}}
        assert engine.model_name(config) == spec.zoo.method, key
    nameless: list[object] = [None, [], {}, {"model": None}, {"model": "text"}, {"model": {}}]
    nameless += [{"model": {"core_method": ""}}, {"model": {"core_method": 3}}]
    for odd in nameless:
        assert engine.model_name(odd) == engine.MODEL_NAME_UNKNOWN, odd
    assert "model.core_method" in engine.MODEL_NAME_UNKNOWN  # says which key is missing
    # A name that is not a plain identifier cannot add fields or lines to the log line.
    forged = engine.model_name({"model": {"core_method": "a, weights=strict\nloaded: x"}})
    assert forged == '"a, weights=strict\\nloaded: x"'
    assert "\n" not in forged
    assert engine.model_name({"model": {"core_method": "x\n"}}) == '"x\\n"'
    long_name = engine.model_name({"model": {"core_method": "-" * 500}})
    assert long_name == '"' + "-" * 80 + '"'
    # A plain identifier is printed as written up to 80 characters; a longer one is cut too.
    assert engine.model_name({"model": {"core_method": "a" * 80}}) == "a" * 80
    assert engine.model_name({"model": {"core_method": "a" * 500}}) == '"' + "a" * 80 + '"'


def test_the_worker_reports_the_eval_noise_every_entry_states(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """``zoo.eval_noise`` is a statement about the plugin; it must be what a run records."""
    archive = _archive(tmp_path / "one.zip", {"model": _member(fake_config())})
    _, emitted, _ = _configure(monkeypatch, tmp_path, SHIPPED_FIRST, {"checkpoint": str(archive)})
    (configured,) = [payload for payload in emitted if payload["type"] == "configured"]
    for key, spec in load_manifest(MANIFEST).models.items():
        assert spec.zoo is not None
        assert spec.zoo.eval_noise == configured["eval_noise"] == "none", key


def test_the_worker_reports_the_model_the_checkpoint_config_names(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """``configured.loaded_model`` is the model plugin.log's ``loaded:`` line names, so a run
    records what it loaded and not only the key it was started under."""
    config = {**fake_config(), "model": {"core_method": "point_pillar_cobevt"}}
    archive = _archive(tmp_path / "one.zip", {"model": _member(config)})
    given = {"checkpoint": str(archive)}

    def model_name(engine: _RecordingEngine) -> str:
        # The real engine sets model_name from its config with this function when it loads.
        return load("engine").model_name(engine.config)

    monkeypatch.setattr(_RecordingEngine, "model_name", property(model_name), raising=False)
    _, emitted, logged = _configure(monkeypatch, tmp_path, SHIPPED_FIRST, given)
    (configured,) = [payload for payload in emitted if payload["type"] == "configured"]
    assert configured["loaded_model"] == "point_pillar_cobevt"
    assert any("model=point_pillar_cobevt" in line for line in logged)


# -- a model that predicts no 3D boxes --------------------------------------------------------


def _engine_without_torch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, postprocess: dict[str, Any]
) -> str:
    """Build the real engine from a config with ``postprocess``, over stand-ins for torch and
    OpenCOOD, and return why it stopped. No model can be built here: a config the engine
    takes stops at the stand-in's missing ``COM_RANGE``, the first thing it needs next."""
    engine = load("engine")

    def nothing(*_args: object) -> None:
        raise AssertionError("the config's own reader and the model must not be reached")

    modules: dict[str, types.SimpleNamespace] = {
        "opencood.hypes_yaml.yaml_utils": types.SimpleNamespace(load_yaml=nothing),
        "opencood.tools.train_utils": types.SimpleNamespace(create_model=nothing),
    }

    def module(name: str) -> types.SimpleNamespace:
        return modules.get(name, types.SimpleNamespace())

    monkeypatch.setattr(engine, "_module", module)
    config = tmp_path / "config.yaml"
    config.write_bytes(config_bytes({**fake_config(), "postprocess": postprocess}))
    with pytest.raises(engine.EngineError) as caught:
        engine.OpenCOODEngine(str(config), str(tmp_path / "none.pth"), work_dir=str(tmp_path))
    return str(caught.value)


def test_a_model_that_predicts_birds_eye_rectangles_is_refused_before_it_is_built(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """PIXOR's post-processor returns four (x, y) corners. A 3D box made of them would have an
    invented height, so the config is refused, and before the weights are looked at."""
    boxes: dict[str, Any] = fake_config()["postprocess"]
    flat = {**boxes, "core_method": "BevPostprocessor"}
    message = _engine_without_torch(monkeypatch, tmp_path, flat)
    assert "postprocess.core_method is BevPostprocessor" in message
    assert "without a height" in message  # why
    assert "Use a checkpoint that predicts 3D boxes" in message  # what to do
    # The same config with a 3D post-processor, or with none named, gets past the check.
    unnamed = {key: value for key, value in boxes.items() if key != "core_method"}
    for postprocess in (boxes, unnamed):
        assert "COM_RANGE" in _engine_without_torch(monkeypatch, tmp_path, postprocess)


# -- a model that prints ----------------------------------------------------------------------

# The real worker as a script, over a stand-in engine that writes to standard output in the
# ways a model can: Python's print, the stream Python started with, and the descriptor itself,
# as native code does.
_PRINTING_WORKER = """\
import os
import sys

import worker


class PrintingEngine:
    com_range = 70.0
    max_cav = 5
    trained_with_noise = None
    model_name = "printing_model"

    def __init__(self, config_path, weights_path, **options):
        print("printed while the model is built")
        os.write(1, b"native text while the model is built\\n")

    def describe(self):
        return {"model": self.model_name}

    def infer(self, base_data, **frame):
        print("printed during a frame")
        sys.__stdout__.write("first stream during a frame\\n")
        sys.__stdout__.flush()
        box = {"center": [18.0, 2.0, -1.5], "size_lwh": [4.0, 2.0, 1.5]}
        return [{**box, "heading": 0.0, "score": 0.9}]


worker.engine.OpenCOODEngine = PrintingEngine
sys.exit(worker.main())
"""


def test_text_a_model_prints_reaches_the_log_and_never_the_protocol(tmp_path: Path) -> None:
    """OpenCOOD's Where2comm prints a line while it is built. The worker's standard output is
    the protocol channel, where the parent ends the run at the first line that is no message."""
    manifest = copy_plugin_for_tests(tmp_path)
    (manifest.parent / "run_worker.py").write_text(_PRINTING_WORKER, encoding="utf-8")
    archive = _archive(tmp_path / "one.zip", {"model": _member(fake_config())})
    predictions = tmp_path / "predictions"
    arguments = ["model", "run", "--manifest", str(manifest), "--scenes", str(_scenes(tmp_path))]
    arguments += ["--out", str(predictions), "--run-id", RUN_ID]
    arguments += ["--model", SHIPPED_FIRST, "--option", f"checkpoint={archive}"]
    main(arguments)

    provenance = read_run_meta(predictions, RUN_ID).provenance
    assert provenance is not None and provenance["status"] == "complete"
    assert len(read_boxes(predictions, RUN_ID, SCENE_ID)) == 1
    work = predictions / ".work" / RUN_ID
    # parent.log has every line the worker wrote on standard output, after "< ".
    lines = (work / "parent.log").read_text(encoding="utf-8").splitlines()
    kinds = [type(decode(line[2:].encode())) for line in lines if line.startswith("< ")]
    assert kinds[0] is Hello
    assert Configured in kinds and Result in kinds
    logged = (work / "plugin.log").read_text(encoding="utf-8").splitlines()
    for text in (
        "printed while the model is built",
        "native text while the model is built",
        "printed during a frame",
        "first stream during a frame",
    ):
        assert text in logged, text


# -- Slurm and the listing ---------------------------------------------------------------------


def test_the_job_script_of_a_new_entry_names_its_key(tmp_path: Path) -> None:
    archive = _two_model_archive(tmp_path / "two-models.zip")
    scene = replace(cooperative_scene(), scene_id=SCENE_ID)
    scenes = _scenes(tmp_path)
    manifest = load_manifest(MANIFEST)
    plan = plan_sbatch(
        manifest,
        select_model(manifest, TWO_MODEL_ARCHIVE),
        scenes_root=scenes,
        scenes={SCENE_ID: scene},
        run_id="r1",
        out_root=tmp_path / "predictions",
        options=RunOptions(model=TWO_MODEL_ARCHIVE, options={"checkpoint": str(archive)}),
        python=Path("/opt/venv/bin/python"),
        logs_dir=tmp_path / "logs",
        results_dir=tmp_path / "results",
        partition="test-partition",
        scratch_template="/scratch/$USER/$SLURM_JOB_ID",
    )
    command = " ".join(plan.command)
    assert f"--model {TWO_MODEL_ARCHIVE}" in command
    assert f'--option "checkpoint=$SCRATCH/checkpoints/checkpoint/{archive.name}"' in command
    # The hints are the manifest's defaults: the job reads them from the same manifest, so
    # the script carries no member path and the same resources as the first model's job.
    assert "checkpoint_config" not in plan.script and "checkpoint_weights" not in plan.script
    assert "#SBATCH --gres=gpu:1" in plan.script and "#SBATCH --mem=16G" in plan.script


def _opencood_entry_point(monkeypatch: pytest.MonkeyPatch) -> None:
    class _OpenCOOD:
        name = "opencood"
        group = "coperceive.models"
        value = "coperceive_opencood_model:MANIFEST"

        def load(self) -> object:
            return MANIFEST

    def entry_points(**_kwargs: object) -> list[_OpenCOOD]:
        return [_OpenCOOD()]

    monkeypatch.setattr(metadata, "entry_points", entry_points)
    registry.clear_cache()


def test_the_registry_resolves_the_plugin_and_its_models(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _opencood_entry_point(monkeypatch)
    try:
        assert [row.name for row in registry.list_plugins()] == ["opencood"]
        manifest = registry.resolve_manifest("opencood", manifest=None)
    finally:
        registry.clear_cache()
    assert manifest.source == MANIFEST
    assert list(manifest.models) == list(REGISTERED)


def test_model_list_json_lets_a_chooser_filter_by_dataset_and_fusion(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _opencood_entry_point(monkeypatch)
    main(["model", "list", "--json"])
    registry.clear_cache()
    (plugin,) = json.loads(capsys.readouterr().out)["plugins"]
    models = plugin["models"]
    assert set(models) == set(REGISTERED)
    # The JSON document is written with sorted keys: the order of its models carries no
    # meaning (the plain listing keeps the manifest's order, the next test).
    assert list(models) == sorted(REGISTERED)
    for key, (dataset, fusion, method, noise) in REGISTERED.items():
        assert models[key]["zoo"] == {
            "title": models[key]["zoo"]["title"],
            "dataset": dataset,
            "fusion": fusion,
            "method": method,
            "modalities": ["lidar"],
            "eval_noise": "none",
            "trained_with_noise": noise,
        }, key
    on_opv2v = sorted(key for key, model in models.items() if model["zoo"]["dataset"] == "opv2v")
    on_v2xset = {SHIPPED_FIRST, "where2comm-lidar-v2xset", "v2xvit-lidar-v2xset"}
    assert on_opv2v == sorted(key for key in REGISTERED if key not in on_v2xset)
    early = [key for key, model in models.items() if model["zoo"]["fusion"] == "early"]
    assert early == ["pointpillar-early-lidar-opv2v", "voxelnet-early-lidar-opv2v"]


def test_model_list_prints_every_model_with_dataset_and_fusion(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _opencood_entry_point(monkeypatch)
    main(["model", "list"])
    registry.clear_cache()
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "opencood  entry-point  coperceive_opencood_model:MANIFEST"
    assert [line.split()[0] for line in lines[1:]] == list(REGISTERED)
    for line, (dataset, fusion, method, _) in zip(lines[1:], REGISTERED.values(), strict=True):
        assert line.startswith("  ") and line.split()[1:5] == [dataset, fusion, method, "lidar"]
    assert lines[1].endswith("  CoBEVT LiDAR (V2XSet)")
    assert lines[-1].endswith("  V2X-ViT LiDAR, trained with simulated noise (V2XSet)")
