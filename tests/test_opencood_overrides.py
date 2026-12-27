# SPDX-License-Identifier: Apache-2.0
"""The OpenCOOD plugin's config overrides: checked against the checkpoint's own config, set
before the config's parser runs, and refused where they could not hold.

The engine runs over ``tests/fake_opencood`` (whose ``load_point_pillar_params`` computes the
grid size and the anchor counts from the range and the voxel size, as upstream's parser
does) with a stub ``torch``. The configs and archives are synthetic.
"""

from __future__ import annotations

import hashlib
import json
import sys
import types
import zipfile
from collections import OrderedDict
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import yaml

from tests.opencood_plugin import (
    FAKE_OPENCOOD_PARENT,
    config_bytes,
    fake_config,
    load,
    write_checkpoint,
)

THRESHOLD = ("postprocess", "target_args", "score_threshold")
# The hypes file of a point-pillar model, with a YAML anchor shared by two sections.
HYPES = """\
name: point_pillar_fake
yaml_parser: load_point_pillar_params
train_params: {max_cav: 5}
fusion: {core_method: IntermediateFusionDataset, args: []}
preprocess:
  core_method: SpVoxelPreprocessor
  args: {voxel_size: [0.4, 0.4, 4], max_points_per_voxel: 32}
  cav_lidar_range: &cav_lidar [-140.8, -40, -3, 140.8, 40, 1]
postprocess:
  core_method: VoxelPostprocessor
  order: hwl
  anchor_args: {cav_lidar_range: *cav_lidar, l: 3.9, w: 1.6, h: 1.56, r: [0, 90], num: 2, W: 1}
  target_args: {score_threshold: 0.2}
model:
  core_method: point_pillar_fake
  args: {point_pillar_scatter: {num_features: 64}}
"""


def _overrides() -> Any:
    return load("opencood_overrides")


class _Torch(types.ModuleType):
    """Just enough ``torch`` for the engine (torch 2.7: the weights-only load is safe)."""

    __version__ = "2.7.0"

    def __init__(self) -> None:
        super().__init__("torch")

    def load(self, path: str, map_location: object = None, **kwargs: object) -> object:
        del path, map_location, kwargs
        return {"model": {"fake.weight": object()}}

    def manual_seed(self, seed: int) -> None:
        del seed


@pytest.fixture
def fake_opencood(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "path", [str(FAKE_OPENCOOD_PARENT), *sys.path])
    monkeypatch.setitem(sys.modules, "torch", _Torch())


def _engine(tmp_path: Path, text: str, **kwargs: object) -> Any:
    config = tmp_path / "config.yaml"
    config.write_text(text, encoding="utf-8")
    weights = tmp_path / "weights.pth"
    weights.write_bytes(b"stub weights; the stub torch never parses them")
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    return load("engine").OpenCOODEngine(str(config), str(weights), work_dir=str(work), **kwargs)


# -- what the config can take ----------------------------------------------------------------


def test_each_kind_of_value_replaces_a_value_of_its_own_kind() -> None:
    config = {
        "a": {"flag": True, "count": 5, "rate": 0.2, "order": "hwl", "range": [1.0, 2, 3]},
        "n": {"big": np.int64(7), "small": np.float32(0.5), "pair": (1, 2)},
    }
    rows = [
        (("a", "flag"), False),
        (("a", "count"), 3),
        (("a", "rate"), 1),
        (("a", "order"), "lwh"),
        (("a", "range"), [0.5, 4, 6]),
        (("n", "big"), 8),
        (("n", "small"), 0.25),
        (("n", "pair"), [3, 4]),
    ]
    checked = _overrides().check(config, rows)
    assert [row["base"] for row in checked] == [True, 5, 0.2, "hwl", [1.0, 2, 3], 7, 0.5, [1, 2]]
    applied, values = _overrides().apply(config, rows)
    assert applied["a"]["rate"] == 1.0 and isinstance(applied["a"]["rate"], float)
    assert applied["n"]["pair"] == (3, 4) and applied["a"]["range"] == [0.5, 4, 6]
    assert values[2] == (("a", "rate"), 1.0)
    assert config["a"]["rate"] == 0.2  # the config it was given is not changed


@pytest.mark.parametrize(
    ("path", "value", "message"),
    [
        (("model", "core_method"), "other", "names code"),
        (("yaml_parser",), "load_x_params", "parser function"),
        (("root_dir",), "x", "set by the plugin itself"),
        (("wild_setting", "loc_err"), True, "never applied"),
        (("a", "missing"), 1, "names a key the config does not have"),
        (("b", "c"), 1, "the config has no b"),
        (("a", "flag", "deeper"), 1, "a.flag is not a section"),
        (("a", "flag"), 1, "is true or false in the config"),
        (("a", "count"), 1.5, "is a whole number in the config"),
        (("a", "count"), True, "is a whole number in the config"),
        (("a", "rate"), "0.5", "is a number in the config"),
        (("a", "order"), 1, "is text in the config"),
        (("a", "range"), [1, 2], "a list of 3 values"),
        (("a", "range"), [1, "2", 3], "item 2 is a number"),
        (("a", "grid"), [[1]], "holds lists or sections"),
        (("a", "none"), 1, "is null in the config"),
        (("a", "array"), [1, 2], "is a numpy array"),
        (("a",), 1, "is a section, not a value"),
    ],
)
def test_what_the_config_cannot_take_is_refused(path: Any, value: Any, message: str) -> None:
    config = {
        "a": {
            "flag": True,
            "count": 5,
            "rate": 0.2,
            "order": "hwl",
            "range": [1.0, 2.0, 3.0],
            "grid": [[1]],
            "none": None,
            "array": np.zeros(2),
        }
    }
    with pytest.raises(_overrides().OverrideRefused) as refused:
        _overrides().check(config, [(path, value)])
    assert str(refused.value).startswith(".".join(path) + " ") and message in str(refused.value)


def test_an_option_value_outside_the_shape_is_refused() -> None:
    for text in ("{", '{"path": ["a"]}', '[{"path": [], "value": 1}]', '[{"path": ["a"]}]'):
        with pytest.raises(_overrides().OverrideRefused):
            _overrides().parse_option(text)
    assert _overrides().parse_option("") == []
    assert _overrides().parse_option('[{"path":["a","b"],"value":1}]') == [(("a", "b"), 1)]


# -- set before the parser, held after it ----------------------------------------------------


def test_values_the_parser_computes_follow_an_override(fake_opencood: None, tmp_path: Path) -> None:
    del fake_opencood
    voxel = [{"path": ["preprocess", "args", "voxel_size"], "value": [0.8, 0.8, 4]}]
    built = _engine(
        tmp_path,
        HYPES.replace(", W: 1}", "}"),
        config_overrides=_overrides().parse_rows(voxel),
    )
    config = built.model.config  # the fake create_model keeps the config it was given
    grid = config["model"]["args"]["point_pillar_scatter"]["grid_size"]
    assert grid.tolist() == [352, 100, 1]  # 281.6 m / 0.8, 80 m / 0.8, 4 m / 4
    assert config["postprocess"]["anchor_args"]["vw"] == 0.8
    assert built.describe()["config_overrides"] == "1"


def test_a_value_the_file_shares_through_an_anchor_is_overridden_in_every_place(
    fake_opencood: None, tmp_path: Path
) -> None:
    """A YAML anchor makes two places one object. An override changes only the place it
    names, so one that leaves another place of the same value at the file's is refused,
    naming it; with every place named, each takes its own value."""
    del fake_opencood
    hypes = HYPES.replace(", W: 1}", "}")
    anchor = ["postprocess", "anchor_args", "cav_lidar_range"]
    narrow = [-70.4, -40, -3, 70.4, 40, 1]  # a whole number stays a whole number
    rows = _overrides().parse_rows([{"path": anchor, "value": narrow}])
    with pytest.raises(load("engine").EngineError) as refused:
        _engine(tmp_path, hypes, config_overrides=rows)
    assert (
        "postprocess.anchor_args.cav_lidar_range is one value with preprocess.cav_lidar_range "
        "in the file (a YAML anchor)"
    ) in str(refused.value)
    wide = [-100.0, -40, -3, 100.0, 40, 1]
    both = [
        {"path": anchor, "value": narrow},
        {"path": ["preprocess", "cav_lidar_range"], "value": wide},
    ]
    config = _engine(tmp_path, hypes, config_overrides=_overrides().parse_rows(both)).model.config
    assert config["postprocess"]["anchor_args"]["cav_lidar_range"] == narrow
    assert config["preprocess"]["cav_lidar_range"] == wide


def test_a_shared_section_shares_the_values_inside_it() -> None:
    config = yaml.safe_load("a: &s {x: 1, y: [1, 2]}\nb: *s\nc: {x: 1}\n")
    with pytest.raises(_overrides().OverrideRefused) as refused:
        _overrides().check(config, [(("a", "x"), 2)])
    assert str(refused.value).startswith("a.x is one value with b.x in the file")
    with pytest.raises(_overrides().OverrideRefused, match="b.y is one value with a.y"):
        _overrides().check(config, [(("b", "y"), [3, 4])])
    rows = _overrides().check(config, [(("a", "x"), 2), (("b", "x"), 3), (("c", "x"), 4)])
    assert [row["base"] for row in rows] == [1, 1, 1]
    applied, _ = _overrides().apply(config, [(("a", "x"), 2), (("b", "x"), 3)])
    assert (applied["a"]["x"], applied["b"]["x"], config["a"]["x"]) == (2, 3, 1)


def test_a_section_that_holds_itself_ends_the_walk_and_refuses_overrides() -> None:
    """Such a config cannot be copied to set a value, so the check refuses what the job
    could not apply; without overrides it is read as before."""
    looped: dict[str, object] = {"v": 1}
    looped["self"] = looped
    config = {"loop": looped, "plain": {"v": 1}}
    with pytest.raises(_overrides().OverrideRefused, match="holds a section inside itself"):
        _overrides().check(config, [(("plain", "v"), 2)])
    assert _overrides().check(config, []) == []
    shared = {"x": 1}
    assert _overrides().check({"a": shared, "b": shared, "c": {"v": 1}}, [(("c", "v"), 2)])


def test_a_config_of_ordered_dicts_takes_overrides_and_keeps_its_types(
    fake_opencood: None, tmp_path: Path
) -> None:
    """Some codebases save their config with ``OrderedDict`` sections, which the safe reader
    rebuilds: the check before a job and the run both take an override inside one, and the
    config the model gets still holds ``OrderedDict``s in the file's order."""
    del fake_opencood
    config = fake_config()
    target = OrderedDict([("score_threshold", 0.2), ("a_later_key", 1)])
    config["postprocess"] = OrderedDict({**config["postprocess"], "target_args": target})
    text = yaml.dump(config)
    assert "!!python/object/apply:collections.OrderedDict" in text
    rows = [{"path": list(THRESHOLD), "value": 0.5}]
    archive = tmp_path / "ordered.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("model/config.yaml", text)
        bundle.writestr("model/net_epoch1.pth", b"never read by the check")
    request = {"options": {"checkpoint": str(archive)}, "overrides": rows}
    code, answer = load("worker").check_overrides(json.dumps(request))
    assert (code, answer["overrides"]) == (0, [{**rows[0], "base": 0.2}])
    built = _engine(tmp_path, text, config_overrides=_overrides().parse_rows(rows))
    post = built.model.config["postprocess"]
    kinds: list[object] = [type(section) for section in (post, post["target_args"])]
    assert kinds == [OrderedDict, OrderedDict]
    assert list(post["target_args"].items()) == [("score_threshold", 0.5), ("a_later_key", 1)]


def test_a_value_the_parser_sets_back_is_refused(fake_opencood: None, tmp_path: Path) -> None:
    del fake_opencood
    rows = _overrides().parse_rows([{"path": ["postprocess", "anchor_args", "W"], "value": 9}])
    with pytest.raises(load("engine").EngineError) as refused:
        _engine(tmp_path, HYPES, config_overrides=rows)
    assert "postprocess.anchor_args.W is computed by the config's yaml_parser" in str(refused.value)


def test_the_run_logs_each_override_and_takes_it(fake_opencood: None, tmp_path: Path) -> None:
    del fake_opencood
    logs: list[str] = []
    rows = _overrides().parse_rows([{"path": list(THRESHOLD), "value": 0.5}])
    built = _engine(tmp_path, yaml.safe_dump(fake_config()), config_overrides=rows, log=logs.append)
    assert built.model.config["postprocess"]["target_args"]["score_threshold"] == 0.5
    assert "config override postprocess.target_args.score_threshold: 0.2 -> 0.5" in logs
    plain = _engine(tmp_path, yaml.safe_dump(fake_config()))
    assert plain.describe()["config_overrides"] == "0"


def test_the_option_score_threshold_and_its_override_are_one_too_many(
    fake_opencood: None, tmp_path: Path
) -> None:
    del fake_opencood
    rows = _overrides().parse_rows([{"path": list(THRESHOLD), "value": 0.5}])
    with pytest.raises(load("engine").EngineError, match="score_threshold too"):
        _engine(tmp_path, yaml.safe_dump(fake_config()), config_overrides=rows, score_threshold=0.3)


def test_overrides_never_reach_open_coods_own_loader(fake_opencood: None, tmp_path: Path) -> None:
    """A config only upstream's code-running loader reads cannot take overrides, trusted or
    not: they are set before the parser, which that loader does not allow."""
    del fake_opencood
    tag = "extra: !!python/object/apply:fractions.Fraction [1, 3]\n"
    text = yaml.safe_dump(fake_config()) + tag
    rows = _overrides().parse_rows([{"path": list(THRESHOLD), "value": 0.5}])
    with pytest.raises(load("engine").EngineError, match="run this checkpoint without config"):
        _engine(tmp_path, text, config_overrides=rows, trust_checkpoint_pickle=True)


# -- the check before a job: the archive's config, read without extracting it -----------------


def _check(tmp_path: Path, rows: list[dict[str, object]], **options: object) -> tuple[int, Any]:
    archive = write_checkpoint(tmp_path / "ckpt.zip")
    request = {"options": {"checkpoint": str(archive), **options}, "overrides": rows}
    return load("worker").check_overrides(json.dumps(request))


def test_the_check_reads_the_config_member_and_writes_nothing(tmp_path: Path) -> None:
    code, answer = _check(tmp_path, [{"path": list(THRESHOLD), "value": 0.5}])
    assert code == 0
    assert answer == {
        "config": "ckpt.zip: cobevt-lidar/config.yaml",
        "base_sha256": hashlib.sha256(config_bytes()).hexdigest(),
        "overrides": [{"path": list(THRESHOLD), "base": 0.2, "value": 0.5}],
    }
    assert sorted(path.name for path in tmp_path.iterdir()) == ["ckpt.zip"]


@pytest.mark.parametrize(
    ("rows", "options", "message"),
    [
        ([{"path": ["fusion", "core_method"], "value": "X"}], {}, "names code"),
        ([{"path": list(THRESHOLD), "value": 0.5}], {"score_threshold": 0.1}, "score_threshold"),
        ([{"path": list(THRESHOLD), "value": 0.5}], {"checkpoint_config": "no.yaml"}, "not in"),
        ([{"path": list(THRESHOLD), "value": 0.5}], {"checkpoint": ""}, "checkpoint=FILE"),
        ("not rows", {}, "not a list"),
    ],
)
def test_the_check_answers_a_refusal_as_one_message(
    tmp_path: Path, rows: Any, options: dict[str, object], message: str
) -> None:
    code, answer = _check(tmp_path, rows, **options)
    assert code == 1 and set(answer) == {"error"} and message in answer["error"]


def test_a_config_only_upstreams_loader_reads_is_refused_before_a_job(tmp_path: Path) -> None:
    text = yaml.safe_dump(fake_config()) + "extra: !!python/object/apply:os.getcwd []\n"
    archive = tmp_path / "ckpt.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("m/config.yaml", text)
        bundle.writestr("m/net_epoch_bestval_at_1.pth", b"weights")
    request: dict[str, object] = {"options": {"checkpoint": str(archive)}, "overrides": []}
    code, answer = load("worker").check_overrides(json.dumps(request))
    assert code == 1 and "need this plugin's safe reader" in answer["error"]


def test_a_parser_that_is_not_a_bare_name_is_refused_before_a_job(tmp_path: Path) -> None:
    """The rule the job applies before it calls the parser, checked without calling it."""
    config = {**fake_config(), "yaml_parser": "__import__('os').getcwd"}
    archive = write_checkpoint(tmp_path / "ckpt.zip", config=config)
    request: dict[str, object] = {"options": {"checkpoint": str(archive)}, "overrides": []}
    code, answer = load("worker").check_overrides(json.dumps(request))
    assert code == 1 and "not the bare name of a load_<name>_params" in answer["error"]
    assert "even with trust_checkpoint_pickle=true" in answer["error"]
    config["yaml_parser"] = "load_point_pillar_params"
    write_checkpoint(archive, config=config)
    assert load("worker").check_overrides(json.dumps(request))[0] == 0


@pytest.mark.parametrize(
    ("package", "named"),
    [("", "opencood.hypes_yaml.yaml_utils"), ("v2xvit", "v2xvit.hypes_yaml.yaml_utils")],
)
def test_the_check_before_a_job_names_the_package_of_the_code_package_option(
    tmp_path: Path, package: str, named: str
) -> None:
    config = {**fake_config(), "yaml_parser": "print"}
    archive = write_checkpoint(tmp_path / "ckpt.zip", config=config)
    options: dict[str, object] = {"checkpoint": str(archive), "code_package": package}
    request: dict[str, object] = {"options": options, "overrides": []}
    code, answer = load("worker").check_overrides(json.dumps(request))
    assert code == 1 and f"load_<name>_params function of {named}." in answer["error"]


def test_the_check_before_a_job_refuses_a_code_package_that_is_not_a_name(
    tmp_path: Path,
) -> None:
    config = {**fake_config(), "yaml_parser": "load_point_pillar_params"}
    archive = write_checkpoint(tmp_path / "ckpt.zip", config=config)
    options: dict[str, object] = {"checkpoint": str(archive), "code_package": "a.b"}
    request: dict[str, object] = {"options": options, "overrides": []}
    code, answer = load("worker").check_overrides(json.dumps(request))
    assert code == 1 and "--option code_package must be the name" in answer["error"]
