# SPDX-License-Identifier: Apache-2.0
"""The optional ``zoo`` block of a model (spec §Zoo entry) and how ``model list`` shows it."""

from __future__ import annotations

import json
from importlib import metadata
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from coperceive.cli import main
from coperceive.models import registry
from coperceive.models.spec import FUSION_KINDS, ModelSpecError, ZooEntry, parse_manifest

from tests.fake_model_plugin import MANIFEST as FAKE

ZOO: dict[str, Any] = {
    "title": "Fake fusion (synthetic set)",
    "dataset": "synthetic-set",
    "fusion": "intermediate",
    "method": "fake_fuse",
    "eval_noise": "none",
    "trained_with_noise": {"async": False, "loc_err": True, "xyz_std": 0.2, "seed": 7},
}


def _payload(zoo: object = None) -> dict[str, Any]:
    """The fake plugin's manifest, with ``zoo`` on its ``default`` model when given."""
    loaded = yaml.safe_load(FAKE.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    payload = cast(dict[str, Any], loaded)
    if zoo is not None:
        payload["models"]["default"]["zoo"] = zoo
    return payload


def _zoo(**changes: object) -> dict[str, Any]:
    return {**ZOO, **changes}


def _without(key: str) -> dict[str, Any]:
    return {name: value for name, value in ZOO.items() if name != key}


# -- the manifest block ----------------------------------------------------------------------


def test_a_zoo_block_is_read_into_the_model_spec() -> None:
    spec = parse_manifest(_payload(ZOO), source=None).models["default"]
    assert spec.zoo == ZooEntry(
        title="Fake fusion (synthetic set)",
        dataset="synthetic-set",
        fusion="intermediate",
        method="fake_fuse",
        eval_noise="none",
        trained_with_noise={"async": False, "loc_err": True, "xyz_std": 0.2, "seed": 7},
    )


def test_a_model_without_a_zoo_block_has_none() -> None:
    manifest = parse_manifest(_payload(), source=None)
    assert manifest.models["default"].zoo is None
    # An explicit null is the same as leaving the block out.
    payload = _payload()
    payload["models"]["default"]["zoo"] = None
    assert parse_manifest(payload, source=None).models["default"].zoo is None
    # A zoo block on one model says nothing about the others.
    assert parse_manifest(_payload(ZOO), source=None).models["known-answer"].zoo is None


@pytest.mark.parametrize("key", ["title", "dataset", "fusion", "method", "eval_noise"])
def test_every_zoo_key_is_required_and_named_by_its_path(key: str) -> None:
    with pytest.raises(ModelSpecError, match=rf"models\.default\.zoo\.{key}: required"):
        parse_manifest(_payload(_without(key)), source=None)


def test_trained_with_noise_must_be_written_even_when_it_is_null() -> None:
    with pytest.raises(ModelSpecError) as caught:
        parse_manifest(_payload(_without("trained_with_noise")), source=None)
    message = str(caught.value)
    assert message.startswith("models.default.zoo.trained_with_noise: required")
    assert "write null" in message  # what the author can do
    spec = parse_manifest(_payload(_zoo(trained_with_noise=None)), source=None).models["default"]
    assert spec.zoo is not None
    assert spec.zoo.trained_with_noise is None


def test_an_unknown_zoo_key_is_an_error_naming_its_path() -> None:
    with pytest.raises(ModelSpecError, match=r"models\.default\.zoo\.ap: unknown key"):
        parse_manifest(_payload(_zoo(ap=0.9)), source=None)


def test_the_zoo_block_must_be_a_mapping() -> None:
    with pytest.raises(ModelSpecError, match=r"models\.default\.zoo: expected a mapping"):
        parse_manifest(_payload("intermediate"), source=None)


def test_fusion_is_one_of_the_three_kinds() -> None:
    assert FUSION_KINDS == ("early", "late", "intermediate")
    for kind in FUSION_KINDS:
        spec = parse_manifest(_payload(_zoo(fusion=kind)), source=None).models["default"]
        assert spec.zoo is not None and spec.zoo.fusion == kind
    with pytest.raises(ModelSpecError) as caught:
        parse_manifest(_payload(_zoo(fusion="Intermediate")), source=None)
    message = str(caught.value)
    assert message.startswith("models.default.zoo.fusion: expected one of")
    assert "early, late, intermediate" in message and "'Intermediate'" in message


@pytest.mark.parametrize("key", ["dataset", "method", "eval_noise"])
@pytest.mark.parametrize("value", ["OPV2V", "two words", "a/b", "caf\u00e9", "x\n"])
def test_zoo_names_are_lower_case_identifiers(key: str, value: str) -> None:
    expected = rf"models\.default\.zoo\.{key}: expected \[a-z0-9_-\]"
    with pytest.raises(ModelSpecError, match=expected):
        parse_manifest(_payload(_zoo(**{key: value})), source=None)


@pytest.mark.parametrize("key", ["title", "dataset", "fusion", "method", "eval_noise"])
@pytest.mark.parametrize("value", ["", 3, True, ["a"]])
def test_zoo_strings_must_be_non_empty_strings(key: str, value: object) -> None:
    with pytest.raises(ModelSpecError, match=rf"models\.default\.zoo\.{key}: "):
        parse_manifest(_payload(_zoo(**{key: value})), source=None)


@pytest.mark.parametrize(
    "title",
    [
        "two\nlines",
        " leading",
        "trailing ",
        "two  spaces",
        "a\ttab",
        "line\r\nbreak",
        "colour \x1b[31mred",  # a terminal escape sequence
        "bell\x07",
        "zero\u200bwidth",
    ],
)
def test_the_title_is_one_plain_line(title: str) -> None:
    with pytest.raises(ModelSpecError, match=r"models\.default\.zoo\.title: expected one line"):
        parse_manifest(_payload(_zoo(title=title)), source=None)


def test_the_title_may_hold_punctuation_and_non_ascii_text() -> None:
    title = 'Caf\u00e9 fusion: `$HOME` "quoted" - 50 % (v2)'
    spec = parse_manifest(_payload(_zoo(title=title)), source=None).models["default"]
    assert spec.zoo is not None and spec.zoo.title == title


@pytest.mark.parametrize(
    ("value", "path"),
    [
        ("off", "trained_with_noise: expected null or a mapping"),
        ([{"async": True}], "trained_with_noise: expected null or a mapping"),
        ({"async": {"on": True}}, "trained_with_noise.async: expected a boolean"),
        ({"stds": [0.2, 0.2]}, "trained_with_noise.stds: expected a boolean"),
        ({"loc_err": None}, "trained_with_noise.loc_err: expected a boolean"),
        ({"xyz_std": float("nan")}, "trained_with_noise.xyz_std: expected a boolean"),
        ({"xyz_std": float("inf")}, "trained_with_noise.xyz_std: expected a boolean"),
        ({"": True}, "trained_with_noise: keys are non-empty strings"),
        ({1: True}, "trained_with_noise: keys are non-empty strings"),
    ],
)
def test_trained_with_noise_is_null_or_a_flat_map(value: object, path: str) -> None:
    with pytest.raises(ModelSpecError) as caught:
        parse_manifest(_payload(_zoo(trained_with_noise=value)), source=None)
    assert str(caught.value).startswith(f"models.default.zoo.{path}")


def test_trained_with_noise_keeps_booleans_numbers_and_strings_as_written() -> None:
    record = {"async": True, "async_mode": "sim", "async_overhead": 100, "xyz_std": 0.2}
    stated = parse_manifest(_payload(_zoo(trained_with_noise=record)), source=None)
    spec = stated.models["default"]
    assert spec.zoo is not None
    assert spec.zoo.trained_with_noise == record
    # An empty mapping is a statement too: a noise block with none of the known keys.
    empty = parse_manifest(_payload(_zoo(trained_with_noise={})), source=None).models["default"]
    assert empty.zoo is not None and empty.zoo.trained_with_noise == {}


# -- model list --------------------------------------------------------------------------------


class _EntryPoint:
    """An entry point that names a manifest file written by the test."""

    group = "coperceive.models"

    def __init__(self, name: str, path: Path | None, *, banner: str = "") -> None:
        self.name = name
        self.value = f"{name}_plugin:MANIFEST"
        self.path = path
        self.banner = banner

    def load(self) -> object:
        if self.banner:
            print(self.banner)
        if self.path is None:
            raise RuntimeError("no GPU\n  on this node")
        return self.path


def _install(monkeypatch: pytest.MonkeyPatch, *entries: _EntryPoint) -> None:
    def entry_points(**kwargs: object) -> list[_EntryPoint]:
        return [entry for entry in entries if kwargs.get("group") in (None, entry.group)]

    monkeypatch.setattr(metadata, "entry_points", entry_points)
    registry.clear_cache()


def _manifest_file(tmp_path: Path, name: str, zoo: dict[str, dict[str, Any]]) -> Path:
    """A copy of the fake manifest called ``name`` with a zoo block on the models in ``zoo``."""
    payload = _payload()
    payload["name"] = name
    for key, block in zoo.items():
        payload["models"][key]["zoo"] = block
    path = tmp_path / f"{name}.yaml"
    path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    return path


def test_model_list_json_adds_zoo_only_where_the_manifest_states_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _install(monkeypatch, _EntryPoint("zoo", _manifest_file(tmp_path, "zoo", {"default": ZOO})))
    main(["model", "list", "--json"])
    payload = json.loads(capsys.readouterr().out)
    registry.clear_cache()
    assert payload["format"] == "coperceive-model-list"
    assert payload["format_version"] == 1  # additive: the format version does not change
    (plugin,) = payload["plugins"]
    models = plugin["models"]
    assert models["default"]["zoo"] == {
        "title": "Fake fusion (synthetic set)",
        "dataset": "synthetic-set",
        "fusion": "intermediate",
        "method": "fake_fuse",
        # Taken from inputs.modalities of the model, in manifest order.
        "modalities": ["camera", "lidar"],
        "eval_noise": "none",
        "trained_with_noise": {"async": False, "loc_err": True, "xyz_std": 0.2, "seed": 7},
    }
    # A model without the block has no key at all (not null): a reader that predates the
    # key and one that knows it both see "not stated".
    assert "zoo" not in models["known-answer"]
    # Every key a model had before is still there, unchanged.
    assert models["default"]["options"] == ["extra", "misbehave"]
    assert models["default"]["raw_inputs"] is False


def test_model_list_json_writes_a_stated_null_as_null(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _manifest_file(tmp_path, "zoo", {"default": _zoo(trained_with_noise=None)})
    _install(monkeypatch, _EntryPoint("zoo", path))
    main(["model", "list", "--json"])
    payload = json.loads(capsys.readouterr().out)
    registry.clear_cache()
    zoo = payload["plugins"][0]["models"]["default"]["zoo"]
    assert "trained_with_noise" in zoo and zoo["trained_with_noise"] is None


def test_model_list_prints_each_plugins_models_under_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    other = _zoo(title="Other", dataset="set-b", fusion="early", method="m", eval_noise="none")
    path = _manifest_file(tmp_path, "zoo", {"default": ZOO, "known-answer": other})
    _install(monkeypatch, _EntryPoint("zoo", path), _EntryPoint("plain", FAKE))
    main(["model", "list"])
    out = capsys.readouterr().out
    registry.clear_cache()
    # `plain` names the fake manifest, whose own name is `fake`: listed with the reason, as
    # the JSON listing does, and the plugin with zoo blocks gets aligned columns.
    assert out.splitlines() == [
        "plain  entry-point  plain_plugin:MANIFEST",
        "  manifest not read: entry point 'plain' names a manifest called 'fake'",
        "zoo    entry-point  zoo_plugin:MANIFEST",
        "  default       synthetic-set  intermediate  fake_fuse  camera,lidar  "
        "Fake fusion (synthetic set)",
        "  known-answer  set-b          early         m          camera        Other",
    ]


def test_model_list_prints_a_bare_key_for_a_model_without_a_zoo_block(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _install(monkeypatch, _EntryPoint("zoo", _manifest_file(tmp_path, "zoo", {"default": ZOO})))
    main(["model", "list"])
    lines = capsys.readouterr().out.splitlines()
    registry.clear_cache()
    assert lines[0] == "zoo  entry-point  zoo_plugin:MANIFEST"
    assert lines[1].split() == [
        "default",
        "synthetic-set",
        "intermediate",
        "fake_fuse",
        "camera,lidar",
        *"Fake fusion (synthetic set)".split(),
    ]
    assert lines[2] == "  known-answer"
    assert all(line == line.rstrip() for line in lines)


def test_model_list_keeps_a_plugin_whose_import_fails_and_its_prints_off_stdout(
    monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    """The plain listing reads manifests now, so it treats a misbehaving plugin as the JSON
    listing does: one reason line under the plugin (line breaks folded), the other plugins
    still listed, and whatever the import prints on stderr."""
    _install(
        monkeypatch,
        _EntryPoint("broken", None, banner="banner from the broken plugin"),
        _EntryPoint("fake", FAKE, banner="banner from the fake plugin"),
    )
    main(["model", "list"])
    captured = capfd.readouterr()
    registry.clear_cache()
    assert captured.out.splitlines() == [
        "broken  entry-point  broken_plugin:MANIFEST",
        "  manifest not read: no GPU on this node",
        "fake    entry-point  fake_plugin:MANIFEST",
        "  default",
        "  known-answer",
    ]
    assert "banner from the broken plugin" in captured.err
    assert "banner from the fake plugin" in captured.err


def test_model_list_without_plugins_says_so(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _install(monkeypatch)
    main(["model", "list"])
    out = capsys.readouterr().out
    registry.clear_cache()
    assert out == "no model plugins installed (entry point group coperceive.models)\n"


def test_the_json_listing_names_the_option_of_each_models_checkpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The app asks for a model's checkpoint by this key, not by the option's name: a manifest
    may call the option anything, and a plain option may be called ``checkpoint``."""
    payload = _payload()
    text = {"type": "str", "default": "", "description": "a file"}
    payload["models"]["default"]["options"] = {"weights": text}
    payload["models"]["default"]["checkpoint"] = {"option": "weights"}
    payload["models"]["known-answer"]["options"]["checkpoint"] = text
    path = tmp_path / "named.yaml"
    path.write_text(yaml.safe_dump(payload), encoding="utf-8")
    _install(monkeypatch, _EntryPoint("fake", path))
    main(["model", "list", "--json"])
    (plugin,) = json.loads(capsys.readouterr().out)["plugins"]
    registry.clear_cache()
    assert plugin["error"] is None
    models = plugin["models"]
    assert models["default"]["options"] == ["weights"]
    assert models["default"]["checkpoint_option"] == "weights"
    assert "checkpoint" in models["known-answer"]["options"]
    assert models["known-answer"]["checkpoint_option"] is None
