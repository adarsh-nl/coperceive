# SPDX-License-Identifier: Apache-2.0
"""The built-in evaluation presets (``coperceive/evaluation/presets.yaml``): the registry
loads, every preset is complete and sourced, and every hash is pinned.

"Locked" is what ``GOLDEN`` enforces. A change to the config or the requirements of a shipped
preset changes its hash and fails here. The fix is a new preset with the next version in its
id, never a new value in this table for an existing id (docs/adr/0025-evaluation-presets.md).
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from coperceive.evaluation.config import DEFAULT_CONFIG, config_json, parse_config
from coperceive.evaluation.presets import (
    CONFIG_KEYS,
    PRESETS_FILE,
    REQUIREMENT_KEYS,
    PresetError,
    get_preset,
    load_presets,
    parse_presets,
    requirements_json,
)
from coperceive.evaluation.report import Row, preset_line
from coperceive.evaluation.scoring import config_sha256

ROOT = Path(__file__).resolve().parent.parent
PRESETS_PATH = ROOT / "coperceive" / "evaluation" / PRESETS_FILE

# id -> sha256 of the canonical JSON of {id, config, requirements}. Never edit a value here:
# a different hash means a shipped preset changed, and that needs a new versioned id.
GOLDEN = {
    "coperceive-default-v1": "fbba943623807aaf9649fbc96efe97eb1a871973fbfb5f66dcf85dbc8fb57dac",
    "coperceive-legacy-v1": "7cbf38c2a459365374e7e6c94684d798ef6386c26ccb432df7817bab0053f8ed",
    "griffin-25m-acceptance-iou-v1": (
        "7600d9a0678398215652a1c3aa6586ace539fd63cad89d86918cfb10e718d8ff"
    ),
    "griffin-25m-acceptance-iou-mapped-v1": (
        "99373a90f5d957ce18caa9d54b6418a45da93cf89f09c2c485e7ddd8c139e4b2"
    ),
    "griffin-25m-acceptance-centre-v1": (
        "e1a861ad3ef4cccdca9a608a942c2e8f8a8c08aa77774411c0d3e322fc77ff0c"
    ),
    "griffin-25m-acceptance-centre-mapped-v1": (
        "2e6b96d91dfc815f32ddb21a48b1745397e522da600ef5c831f3caad041cffa6"
    ),
    "opencood-style-v1": "54ea8953416572ac76a9ff06a825c4468cd28f652c4ac5e626aefab2207df303",
}
# The canonical form, written out by hand for two presets: sorted keys, no spaces, floats as
# Python prints them, null for "not declared".
CANONICAL = {
    "coperceive-default-v1": (
        '{"config":{"class_thresholds":{},"comm_range_m":70.0,"criterion":"iou_bev",'
        '"display_threshold":0.5,"gt_class_map":{},"gt_scope":"connected_union",'
        '"ignore_gt_visibility_below":null,"max_range_m":null,"ranking_scope":"per_frame",'
        '"score_threshold":0.3,"thresholds":[0.5,0.7]},"id":"coperceive-default-v1",'
        '"requirements":{"classes":null,"dataset":null,"min_prediction_score":null,'
        '"noise":null,"split":null}}'
    ),
    "griffin-25m-acceptance-iou-mapped-v1": (
        '{"config":{"class_thresholds":{},"comm_range_m":70.0,"criterion":"iou_bev",'
        '"display_threshold":0.5,"gt_class_map":{"bus":"car","motorcycle":"bicycle",'
        '"truck":"car"},"gt_scope":"ego_only","ignore_gt_visibility_below":null,'
        '"max_range_m":50.0,"ranking_scope":"pooled","score_threshold":0.4,'
        '"thresholds":[0.5,0.7]},"id":"griffin-25m-acceptance-iou-mapped-v1",'
        '"requirements":{"classes":["car","bicycle","pedestrian"],"dataset":"griffin-25m",'
        '"min_prediction_score":0.05,"noise":"none","split":"val"}}'
    ),
}
_REPO_FILE = re.compile(
    r"\b((?:coperceive|docs|plugins|tests)/[A-Za-z0-9_./-]+\.(?:py|md|yaml|json))(?:::(\w+))?"
)
_DROP = object()


def _file() -> dict[str, Any]:
    """The presets file decoded afresh, with no object shared between two presets."""
    loaded = yaml.safe_load(PRESETS_PATH.read_text(encoding="utf-8"))
    return cast(dict[str, Any], json.loads(json.dumps(loaded)))


def _edited(at: tuple[str, ...], key: str, value: object, *, preset: int = 0) -> dict[str, Any]:
    """The file with one key of one preset replaced, or removed with ``_DROP``."""
    document = _file()
    node = document["presets"][preset]
    for name in at:
        node = node[name]
    if value is _DROP:
        del node[key]
    else:
        node[key] = value
    return document


# --- the registry ---------------------------------------------------------------------------


def test_the_registry_loads_and_its_ids_are_unique_and_versioned() -> None:
    presets = load_presets()
    ids = [preset.id for preset in presets]
    assert ids == list(GOLDEN)
    assert len(set(ids)) == len(ids)
    for preset in presets:
        assert re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*-v[1-9][0-9]*", preset.id), preset.id
        assert get_preset(preset.id) is preset
        assert preset.title and preset.summary
        assert preset.reference == {"id": preset.id, "sha256": preset.sha256}


def test_every_shipped_preset_has_its_hash_pinned() -> None:
    actual = {preset.id: preset.sha256 for preset in load_presets()}
    assert actual == GOLDEN, json.dumps(actual, indent=2)


def test_the_hash_is_the_sha256_of_the_canonical_json_of_id_config_and_requirements() -> None:
    for preset_id, canonical in CANONICAL.items():
        preset = get_preset(preset_id)
        body = {
            "id": preset.id,
            "config": config_json(preset.config),
            "requirements": requirements_json(preset.requirements),
        }
        assert json.dumps(body, sort_keys=True, separators=(",", ":")) == canonical
        assert preset.sha256 == hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        assert set(json.loads(canonical)) == {"id", "config", "requirements"}


def test_every_config_states_every_key_and_round_trips_through_evalconfig() -> None:
    written = {item["id"]: item["config"] for item in _file()["presets"]}
    assert set(CONFIG_KEYS) == set(config_json(DEFAULT_CONFIG))
    for preset in load_presets():
        assert set(written[preset.id]) == set(CONFIG_KEYS), preset.id
        document = config_json(preset.config)
        assert set(document) == set(CONFIG_KEYS)
        assert parse_config(document) == preset.config
        # What metrics.json stores under `config` parses back to the same rules.
        assert parse_config(json.loads(json.dumps(document))) == preset.config
        assert config_json(parse_config(written[preset.id])) == document


def test_the_default_and_legacy_presets_are_the_code_default_and_protocol_legacy() -> None:
    default = get_preset("coperceive-default-v1")
    assert default.config == DEFAULT_CONFIG
    assert config_sha256(default.config) == config_sha256(DEFAULT_CONFIG)
    assert default.sha256 != config_sha256(default.config)
    legacy = get_preset("coperceive-legacy-v1")
    assert legacy.config == parse_config({}, protocol="legacy")
    for preset in (default, legacy):
        assert requirements_json(preset.requirements) == dict.fromkeys(REQUIREMENT_KEYS)


def test_every_value_has_a_source_or_says_what_is_unverified() -> None:
    for preset in load_presets():
        assert set(preset.config_sources) == set(CONFIG_KEYS), preset.id
        declared = {key for key in REQUIREMENT_KEYS if preset.requirements[key] is not None}
        assert set(preset.requirement_sources) == declared, preset.id
        sources = [*preset.config_sources.items(), *preset.requirement_sources.items()]
        for key, source in sources:
            assert source.source or source.unverified, f"{preset.id}: {key}"
        texts = [text for _key, source in sources for text in (source.source, source.unverified)]
        # A cited file of this repository exists, and a cited symbol is in it.
        for text in [*texts, *preset.deviations, preset.approximates]:
            for path, symbol in _REPO_FILE.findall(text or ""):
                assert (ROOT / path).is_file(), f"{preset.id} cites {path}"
                if symbol:
                    assert symbol in (ROOT / path).read_text(encoding="utf-8"), symbol


def test_a_value_the_repository_cannot_source_is_marked_unverified() -> None:
    centre = get_preset("griffin-25m-acceptance-centre-v1")
    assert centre.config_sources["display_threshold"].unverified
    for key in ("ranking_scope", "gt_scope"):
        assert centre.config_sources[key].unverified, key


def test_a_preset_that_approximates_an_outside_protocol_declares_its_deviations() -> None:
    for preset in load_presets():
        own = preset.id.startswith(("coperceive-", "griffin-25m-acceptance-"))
        assert (preset.approximates is None) == own, preset.id
        if preset.approximates is not None:
            assert preset.deviations, preset.id
    assert get_preset("opencood-style-v1").config.thresholds == (0.3, 0.5, 0.7)


def test_an_unknown_id_is_an_error_that_lists_the_ids() -> None:
    with pytest.raises(PresetError) as caught:
        get_preset("coperceive-default")
    message = str(caught.value)
    assert "unknown evaluation preset 'coperceive-default'" in message
    assert "coperceive-default-v1" in message and "eval presets list" in message


# --- locked ---------------------------------------------------------------------------------


def test_a_changed_config_or_requirement_changes_the_hash_and_a_citation_does_not() -> None:
    index = list(GOLDEN).index("griffin-25m-acceptance-iou-v1")
    shipped = load_presets()[index].sha256

    def digest(at: tuple[str, ...], key: str, value: object) -> str:
        return parse_presets(_edited(at, key, value, preset=index))[index].sha256

    assert digest(("config",), "score_threshold", 0.35) != shipped
    assert digest(("requirements",), "split", "test") != shipped
    assert digest((), "id", "griffin-25m-acceptance-iou-v2") != shipped
    # 50 and 50.0 are one number: the hash is taken after the config is parsed.
    assert digest(("config",), "max_range_m", 50) == shipped
    assert digest((), "title", "Another title") == shipped
    assert digest(("sources", "config"), "criterion", {"source": "elsewhere"}) == shipped
    assert digest((), "deviations", ["a new caveat"]) == shipped


@pytest.mark.parametrize(
    ("at", "key", "value", "message"),
    [
        ((), "extra", 1, "presets[0]: unknown key 'extra'"),
        ((), "summary", _DROP, "presets[0]: missing key 'summary'"),
        ((), "id", "Coperceive-Default-v1", "presets[0].id: expected lowercase"),
        ((), "id", "coperceive-default", "presets[0].id: expected lowercase"),
        ((), "id", "coperceive-legacy-v1", "presets[1].id: 'coperceive-legacy-v1' names two"),
        ((), "approximates", "A paper", "presets[0].deviations: a preset that approximates"),
        (("config",), "max_range_m", _DROP, "presets[0].config: missing key 'max_range_m'"),
        (("config",), "typo", 1, "presets[0].config: unknown key 'typo'"),
        (("config",), "protocol", "legacy", "presets[0].config: 'protocol' is not a preset key"),
        (("config",), "display_threshold", 0.6, "presets[0].config.display_threshold: must be"),
        (("config",), "criterion", "iou_3d", "presets[0].config.criterion: expected one of"),
        (("requirements",), "noise", _DROP, "presets[0].requirements: missing key 'noise'"),
        (("requirements",), "ego", "first", "presets[0].requirements: unknown key 'ego'"),
        (("requirements",), "classes", "car", "presets[0].requirements.classes: expected a list"),
        (("requirements",), "classes", ["car", "car"], "classes: expected null or a list"),
        (("requirements",), "min_prediction_score", True, "expected null or a number"),
        # A declared requirement needs its source too.
        (("requirements",), "split", "val", "presets[0].sources.requirements: missing key"),
        (("sources", "config"), "criterion", _DROP, "sources.config: missing key 'criterion'"),
        (("sources", "config"), "criterion", {}, "every value needs a 'source'"),
        (("sources", "config"), "criterion", {"page": 3}, "criterion: unknown key 'page'"),
        (("sources", "config"), "criterion", {"source": " "}, "expected non-empty text"),
    ],
)
def test_a_malformed_presets_file_is_refused_with_the_key_named(
    at: tuple[str, ...], key: str, value: object, message: str
) -> None:
    with pytest.raises(PresetError) as caught:
        parse_presets(_edited(at, key, value))
    assert message in str(caught.value)


def test_a_presets_file_of_another_format_version_is_refused() -> None:
    document = _file()
    document["format_version"] = 2
    with pytest.raises(PresetError, match="format_version 1"):
        parse_presets(document)
    with pytest.raises(PresetError, match="expected a mapping"):
        parse_presets([])


# --- the report line ------------------------------------------------------------------------


def test_the_report_line_names_a_preset_only_when_every_scene_agrees() -> None:
    def row(scene_id: str, preset: tuple[str, str] | None) -> Row:
        return Row(scene_id=scene_id, agent_id="ego", source="single", values={}, preset=preset)

    reference = ("coperceive-default-v1", "ab" * 32)
    assert preset_line([row("a", None), row("b", None)]) is None
    assert preset_line([]) is None
    line = preset_line([row("a", reference), row("a", reference), row("b", reference)])
    assert line == f"evaluation preset: coperceive-default-v1 (sha256 {'ab' * 32})"
    # `eval run --scenes` can leave one run whose scenes were scored under different presets.
    for other in (None, ("opencood-style-v1", "cd" * 32), ("coperceive-default-v1", "cd" * 32)):
        mixed = preset_line([row("a", reference), row("b", other)])
        assert mixed is not None and mixed.startswith("evaluation preset: mixed (")
        assert "coperceive-default-v1 sha256 abababababab" in mixed
        assert ("none" if other is None else f"{other[0]} sha256 cdcdcdcdcdcd") in mixed
        assert "eval run" in mixed
