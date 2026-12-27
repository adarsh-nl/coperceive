# SPDX-License-Identifier: Apache-2.0
# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false
"""Repro card version 2 (the capsule): schema, both validators, and the version 1 leak scan.

The fixture is synthetic. No name, hash or score in it comes from a real run.
"""

from __future__ import annotations

import getpass
import hashlib
import json
import socket
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from coperceive.repro import schema as cards
from coperceive.repro.capsule import card_id, experiment_id, scene_ids_sha256
from coperceive.repro.export import check_card
from coperceive.repro.scrub import leaks, scrub_card, scrub_json

Capsule = dict[str, Any]
COMMIT_CORE = "1a" * 20
COMMIT_PLUGIN = "2b" * 20
ANNOTATIONS = {"$schema", "$id", "$defs", "title", "description"}


@pytest.fixture(autouse=True)
def fixed_runtime_markers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin what the leak scan and the scrubbers take from the machine that runs them.

    They look for the account, the host names and the home folder as substrings, so an
    account named like a word of the fixture would otherwise fail these tests.
    """
    monkeypatch.setattr(getpass, "getuser", lambda: "zz9999")
    monkeypatch.setattr(socket, "gethostname", lambda: "node042.cluster.example")
    monkeypatch.setattr(socket, "getfqdn", lambda: "node042.cluster.example")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: Path("/home/zz9999")))
    monkeypatch.setenv("USER", "zz9999")
    monkeypatch.setenv("LOGNAME", "zz9999")


def _digest(tag: str) -> str:
    return hashlib.sha256(tag.encode("utf-8")).hexdigest()


_CHECKPOINT = {
    "file_name": "fusion-a.pth",
    "sha256": _digest("checkpoint"),
    "md5": "0f" * 16,
    "size_bytes": 1048576,
}
_FAULT = {
    "seed": 3,
    "latency_frames": None,
    "latency_ms": None,
    "packet_loss": None,
    "pose_noise_xy": 0.2,
    "pose_noise_yaw": None,
    "max_agents": None,
    "agent_dropout": None,
}
_SCORES = [
    {
        "threshold": 0.5,
        "map_all": 0.71,
        "map_model": 0.71,
        "classes": [{"category": "vehicle", "ap": 0.71}, {"category": "cyclist", "ap": None}],
    },
    {
        "threshold": 0.7,
        "map_all": 0.52,
        "map_model": 0.52,
        "classes": [{"category": "vehicle", "ap": 0.52}, {"category": "cyclist", "ap": None}],
    },
]
_ROW = {
    "gt": 300,
    "predictions": 320,
    "tp": 240,
    "fp": 80,
    "miss": 60,
    "recovered": 12,
    "lost_by_fusion": 3,
    "precision": 0.75,
    "recall": 0.8,
    "scores": _SCORES,
}
_CAPSULE: Capsule = {
    "schema": "coperceive-repro-card",
    "schema_version": 2,
    "id": "card-0123456789ab",
    "created_utc": "2026-12-01T10:00:00Z",
    "coperceive": {"version": "0.0.0", "git_commit": COMMIT_CORE},
    "dataset": {"id": "synthetic-town", "version": "1", "manifest_sha256": _digest("dataset")},
    "split": {"name": "test", "scene_ids": ["scene_a", "scene_b"], "split_file_sha256": None},
    "pipeline": {"name": "synthetic-plugin fusion-a", "registration_sha256": None, "arguments": []},
    "checkpoint": _CHECKPOINT,
    "code": {"git_commit": COMMIT_PLUGIN},
    "environment": {
        "python": "3.11.9",
        "key_packages": {"numpy": "1.26.4", "torch": "2.4.0"},
        "pip_freeze_sha256": _digest("freeze"),
        "container_image_digest": None,
        "modules": ["python/3.11.9", "cuda/12.1"],
        "cuda": "12.1",
        "driver": "550.54",
    },
    "resources": {"gpus": "gpu:1", "time": "00:30:00", "memory": "16G"},
    "paths": [{"role": "data_roots", "relative": "weights/fusion-a.pth"}],
    "metrics": {"source": "coperceive eval run", "authoritative": True},
    "predictions_sha256": None,
    "pipeline_report": None,
    "perturbation": _FAULT,
    "unknown": ["pipeline.registration_sha256", "predictions_sha256", "split.split_file_sha256"],
    "experiment": {
        "id": "exp-ba9876543210",
        "dataset": {
            "id": "synthetic-town",
            "version": "1",
            "manifest_sha256": _digest("dataset"),
            "adapter": "generic",
        },
        "split": {
            "name": "test",
            "scene_count": 2,
            "scene_ids": ["scene_a", "scene_b"],
            "scene_ids_sha256": _digest("scene ids"),
            "listing_sha256": _digest("listing"),
        },
        "model": {
            "plugin": "synthetic-plugin",
            "plugin_version": "1.0.0",
            "key": "fusion-a",
            "manifest_sha256": _digest("manifest"),
            "code": {
                "forge": "github",
                "owner": "example-lab",
                "name": "example-fusion",
                "commit": COMMIT_PLUGIN,
            },
        },
        "checkpoint": _CHECKPOINT,
        "config": {
            "base_sha256": _digest("base config"),
            "overrides": [
                {"path": ["model", "args", "max_tokens"], "value": 64},
                {"path": ["model", "args", "anchor"], "value": [3.9, 1.6, 1.56]},
                {"path": ["postprocess", "order"], "value": ["nms", "score"]},
            ],
        },
        "eval": {
            "preset": {"id": "bev-default", "sha256": _digest("preset")},
            "protocol": "default",
            "config_sha256": _digest("eval config"),
        },
        "fault": _FAULT,
        "seeds": {"fault": 3, "model": "fixed by the plugin: 0 at start, then per frame"},
    },
    "run": {
        "run_id": "fusion-a-test-01",
        "status": "complete",
        "started_utc": "2026-12-01T09:00:00Z",
        "ended_utc": "2026-12-01T09:20:00Z",
        "scheduler": {"kind": "slurm", "job_id": "1000001", "array_task_id": None},
        "hardware": {"gpu": "Example GPU 24GB"},
        "code": {"coperceive_commit": COMMIT_CORE, "plugin_commit": COMMIT_PLUGIN},
        "counts": {"scenes": 2, "frames_run": 40, "cache_hits": 0, "boxes_written": 320},
        "timings": {
            "staging_s": 4.0,
            "conversion_s": 2.5,
            "inference_s": 60.0,
            "per_sample_s": 1.5,
            "wall_s": 80.25,
        },
        "outputs": {
            "boxes": [
                {"scene_id": "scene_a", "sha256": _digest("boxes a"), "rows": 170},
                {"scene_id": "scene_b", "sha256": _digest("boxes b"), "rows": 150},
            ]
        },
        "eval_noise": "none",
        "trained_with_noise": [
            {"name": "async", "value": True},
            {"name": "async_mode", "value": "sim"},
            {"name": "xyz_std", "value": 0.2},
        ],
        "loaded_model": "fusion_a_net",
    },
    "job": {
        "kind": "model-run",
        "renderer": {"name": "cli", "coperceive_commit": COMMIT_CORE},
        "run_id": "fusion-a-test-01",
        "model": "fusion-a",
        "scene_ids": ["scene_a", "scene_b"],
        "agents": None,
        "source": None,
        "options": [
            {"name": "checkpoint", "value": {"binding": "option-checkpoint"}},
            {"name": "max_tokens", "value": "64"},
            {"name": "trust_checkpoint_pickle", "value": "false"},
            # The experiment's three config overrides, as the one option value that carries
            # them into the job (canonical JSON, sorted by path).
            {
                "name": "config_overrides",
                "value": (
                    '[{"path":["model","args","anchor"],"value":[3.9,1.6,1.56]},'
                    '{"path":["model","args","max_tokens"],"value":64},'
                    '{"path":["postprocess","order"],"value":["nms","score"]}]'
                ),
            },
        ],
        "flags": {
            "evaluate": True,
            "eval_protocol": "default",
            "cache": True,
            "hash_inputs": False,
            "auto_dependencies": True,
            "force": False,
            "frame_timeout_s": None,
            "run_timeout_s": 1200.0,
        },
        "perturbation": "pose_noise_xy=0.2,seed=3",
        "slurm": {
            "job_name": "model-synthetic-plugin-fusion-a-test-01",
            "partition": "gpu",
            "gres": "gpu:1",
            "own_gres": False,
            "constraint": "gpu-a|gpu-b",
            "own_constraint": True,
            "cpus": 8,
            "mem_gb": 16,
            "time": "00:30:00",
            "modules": ["python/3.11.9", "cuda/12.1"],
            "interpreter_module": "python/3.11.9",
            "scratch_template": ["scratch", "$USER", "$SLURM_JOB_ID"],
            "estimate": {
                "samples": 40,
                "models": [
                    {
                        "model": "fusion-a",
                        "source": "manifest",
                        "staging_s": 120.0,
                        "conversion_s": 0,
                        "per_sample_s": 0.5,
                    }
                ],
            },
        },
        "bindings": [
            {
                "name": "option-checkpoint",
                "kind": "file",
                "role": "data_roots",
                "relative": "weights/fusion-a.pth",
                "file_name": "fusion-a.pth",
                "sha256": _digest("checkpoint"),
            },
            {
                "name": "scenes",
                "kind": "dir",
                "role": "data_roots",
                "relative": "scenes/synthetic-town/test",
                "file_name": None,
                "sha256": _digest("listing"),
            },
            {
                "name": "python",
                "kind": "interpreter",
                "role": None,
                "relative": None,
                "file_name": "python",
                "sha256": None,
            },
        ],
        "script_sha256": _digest("script"),
    },
    "results": {
        "summary": {
            "source": "coperceive eval run",
            "criterion": "iou_bev",
            "ranking_scope": "per_frame",
            "gt_scope": "connected_union",
            "run_status": "complete",
            "scenes_evaluated": 2,
            "rows": [
                {"agent_id": "ego", "source": "fused", **_ROW},
                {"agent_id": None, "source": None, **_ROW},
            ],
        }
    },
}
# The hash of the scene ids and the two ids come from the content (the card check refuses
# any other value), so they are stamped here and not written out as literals.
_CAPSULE["experiment"]["split"]["scene_ids_sha256"] = scene_ids_sha256(["scene_a", "scene_b"])
_CAPSULE["experiment"]["id"] = experiment_id(_CAPSULE["experiment"])
_CAPSULE["id"] = card_id(_CAPSULE)
BLOCKS = ("experiment", "run", "job", "results")


def capsule() -> Capsule:
    """A fresh copy through JSON text, so no two parts of it are the same object."""
    return json.loads(json.dumps(_CAPSULE))


def _schema() -> Capsule:
    return json.loads(cards.schema_text(cards.CAPSULE_VERSION))


def _schema_problems(document: Any, schema: Capsule | None = None) -> list[str]:
    """What ``jsonschema`` (a test-only dependency) says, as ``<json path>: <message>``."""
    from jsonschema import Draft202012Validator

    root = _schema() if schema is None else schema
    Draft202012Validator.check_schema(root)
    errors = Draft202012Validator(root).iter_errors(document)
    return [f"{error.json_path}: {error.message}" for error in errors]


def _names(problem: str, path: str) -> bool:
    """A problem names the field at ``path``, or its parent together with the key."""
    if problem.startswith(path + ":"):
        return True
    parent, _, leaf = path.rpartition(".")
    return problem.startswith(parent + ":") and f"'{leaf}'" in problem


def _keywords(node: object) -> set[str]:
    found: set[str] = set()
    if not isinstance(node, dict):
        return found
    for key, value in node.items():
        found.add(str(key))
        if key in ("properties", "$defs"):
            for child in value.values():
                found |= _keywords(child)
        elif key in ("items", "additionalProperties"):
            found |= _keywords(value)
        elif key == "anyOf":
            for child in value:
                found |= _keywords(child)
    return found


def _patterns(node: object) -> list[str]:
    found: list[str] = []
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "pattern":
                found.append(str(value))
            found += _patterns(value)
    elif isinstance(node, list):
        for item in node:
            found += _patterns(item)
    return found


def _keys_beside_a_ref(node: object) -> list[list[str]]:
    """For every schema node that has ``$ref`` and a keyword beside it: its keys, sorted."""
    found: list[list[str]] = []
    if isinstance(node, dict):
        if "$ref" in node and set(node) - ANNOTATIONS - {"$ref"}:
            found.append(sorted(str(key) for key in node))
        for value in node.values():
            found += _keys_beside_a_ref(value)
    elif isinstance(node, list):
        for item in node:
            found += _keys_beside_a_ref(item)
    return found


def _property_names(node: object) -> set[str]:
    found: set[str] = set()
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "properties":
                found |= {str(name) for name in value}
            found |= _property_names(value)
    elif isinstance(node, list):
        for item in node:
            found |= _property_names(item)
    return found


def test_packaged_version_2_schema_matches_the_spec() -> None:
    packaged = cards.schema_text(cards.CAPSULE_VERSION)
    assert packaged == cards.repo_schema_path(cards.CAPSULE_VERSION).read_text(encoding="utf-8")
    assert json.loads(packaged)["properties"]["schema_version"] == {"const": 2}


def test_version_1_stays_the_default_schema_and_the_version_export_writes() -> None:
    assert cards.SCHEMA_VERSION == 1
    assert cards.schema_text() == cards.schema_text(1)
    assert cards.load_schema()["properties"] == cards.load_schema(1)["properties"]
    assert json.loads(cards.schema_text())["properties"]["schema_version"] == {"const": 1}
    assert cards.repo_schema_path().name == "repro-card.schema.json"


def test_asking_for_a_schema_version_that_does_not_exist_says_which_do() -> None:
    with pytest.raises(cards.ReproError, match="versions 1, 2"):
        cards.load_schema(3)


def test_version_2_schema_is_valid_and_uses_only_keywords_the_checker_applies() -> None:
    assert _schema_problems(capsule()) == []  # check_schema runs inside
    assert _keywords(_schema()) - ANNOTATIONS <= cards.SCHEMA_KEYWORDS


@pytest.mark.parametrize("version", [1, 2])
def test_no_schema_node_puts_a_keyword_beside_a_ref(version: int) -> None:
    """The checker follows a ``$ref`` and reads nothing beside it; Draft 2020-12 applies both."""
    assert _keys_beside_a_ref(json.loads(cards.schema_text(version))) == []
    mixed = {"properties": {"field": {"$ref": "#/$defs/name", "maxLength": 3, "title": "x"}}}
    assert _keys_beside_a_ref(mixed) == [["$ref", "maxLength", "title"]]
    assert _keys_beside_a_ref({"$ref": "#/$defs/job", "$defs": {}, "description": "x"}) == []


def test_copies_of_one_string_rule_are_the_same_pattern() -> None:
    """Free text, names and relative paths are each written out more than once in the file."""
    defs = _schema()["$defs"]
    option_value = defs["job"]["properties"]["options"]["items"]["properties"]["value"]
    free_text = {defs[name]["pattern"] for name in ("label", "label_or_null", "value")}
    assert free_text == {option_value["pattern"]}
    assert defs["name"]["pattern"] == defs["name_or_null"]["pattern"]
    assert defs["relative"]["pattern"] == defs["binding"]["properties"]["relative"]["pattern"]


def test_no_version_2_field_name_is_a_credential_key_to_a_version_1_reader() -> None:
    names = _property_names(_schema())
    assert {"experiment", "bindings", "scratch_template"} <= names
    assert leaks(dict.fromkeys(sorted(names))) == []
    # ``unknown`` lists dotted field names as values: none may look like a host name.
    assert leaks([f"x.{name}" for name in sorted(names)]) == []


def test_binding_names_have_no_dot_because_a_dotted_name_can_look_like_a_host() -> None:
    assert leaks(["option.net"]) == ["$[0] contains a hostname or an account name"]
    assert leaks(["option-net", "media-0"]) == []
    names = [binding["name"] for binding in capsule()["job"]["bindings"]]
    assert names == ["option-checkpoint", "scenes", "python"]


def test_every_pattern_refuses_a_trailing_line_feed() -> None:
    """Python's ``$`` also matches before a final line feed; each pattern closes that."""
    patterns = _patterns(_schema())
    assert len(patterns) > 20
    assert [pattern for pattern in patterns if not pattern.endswith("$(?!\\n)")] == []


def test_capsule_validates_with_the_hand_checker_and_with_jsonschema() -> None:
    document = capsule()
    assert cards.validate_card(document) == []
    assert _schema_problems(document) == []


def test_capsule_passes_the_version_1_leak_scan_and_the_card_check() -> None:
    document = capsule()
    assert leaks(document) == []
    assert check_card(document) == []


def test_the_schema_alone_does_not_prove_a_capsule_clean() -> None:
    """A value can fit its pattern and still be refused by the leak scan: a writer must scan."""
    document = capsule()
    document["run"]["run_id"] = "fusion.v2.io"
    document["job"]["run_id"] = "fusion.v2.io"
    assert cards.validate_card(document) == []
    assert _schema_problems(document) == []
    found = [finding.split(" ")[0] for finding in leaks(document)]
    assert found == ["$.run.run_id", "$.job.run_id"]
    assert check_card(document) != []


def test_scrubbing_a_capsule_changes_nothing() -> None:
    """The card scrubber and the bundle's second pass both leave this capsule as it is."""
    document = capsule()
    assert scrub_card(capsule()) == document
    assert scrub_json(capsule()) == document


def test_names_chosen_by_users_are_rows_because_keys_would_be_dropped() -> None:
    document = capsule()
    assert {"name": "max_tokens", "value": "64"} in document["job"]["options"]
    assert document["experiment"]["config"]["overrides"][0]["path"][-1] == "max_tokens"
    as_keys: dict[str, object] = {"options": {"max_tokens": "64"}}
    assert leaks(as_keys) == ["$.options.max_tokens is a credential field"]
    assert scrub_card(as_keys)["options"] == {}


def test_scratch_template_is_segments_so_the_version_1_leak_scan_passes() -> None:
    slurm = capsule()["job"]["slurm"]
    assert leaks(slurm) == []
    as_path = "/" + "/".join(slurm["scratch_template"])
    assert as_path == "/scratch/$USER/$SLURM_JOB_ID"
    assert "$.scratch_template contains a filesystem path" in leaks({"scratch_template": as_path})


def _set(*keys: Any, value: object) -> Callable[[Capsule], None]:
    def change(document: Capsule) -> None:
        target: Any = document
        for key in keys[:-1]:
            target = target[key]
        target[keys[-1]] = value

    return change


def _drop(*keys: Any) -> Callable[[Capsule], None]:
    def change(document: Capsule) -> None:
        target: Any = document
        for key in keys[:-1]:
            target = target[key]
        del target[keys[-1]]

    return change


_BINDING = ("job", "bindings", 0)
_OVERRIDE = ("experiment", "config", "overrides", 0)
_SUMMARY_ROW = ("results", "summary", "rows", 0)
REFUSED: list[tuple[str, Callable[[Capsule], None], str]] = [
    ("unknown top-level key", _set("extra", value=1), "$.extra"),
    ("unknown key in experiment", _set("experiment", "extra", value=1), "$.experiment.extra"),
    ("unknown key in run", _set("run", "extra", value=1), "$.run.extra"),
    ("unknown key in job", _set("job", "extra", value=1), "$.job.extra"),
    ("unknown key in results", _set("results", "extra", value=1), "$.results.extra"),
    ("unknown key in a binding", _set(*_BINDING, "extra", value=1), "$.job.bindings[0].extra"),
    (
        "unknown key in a summary row",
        _set(*_SUMMARY_ROW, "extra", value=1),
        "$.results.summary.rows[0].extra",
    ),
    ("missing experiment", _drop("experiment"), "$.experiment"),
    ("missing run", _drop("run"), "$.run"),
    ("missing job", _drop("job"), "$.job"),
    ("missing results", _drop("results"), "$.results"),
    (
        "experiment checkpoint without md5",
        _drop("experiment", "checkpoint", "md5"),
        "$.experiment.checkpoint.md5",
    ),
    ("bad card id", _set("id", value="card-0123456789AB"), "$.id"),
    ("bad experiment id", _set("experiment", "id", value="exp-12"), "$.experiment.id"),
    (
        "account at host as the GPU",
        _set("run", "hardware", "gpu", value="someone@login"),
        "$.run.hardware.gpu",
    ),
    (
        "ssh address as the repository owner",
        _set("experiment", "model", "code", "owner", value="git@forge"),
        "$.experiment.model.code.owner",
    ),
    (
        "host name as the forge",
        _set("experiment", "model", "code", "forge", value="forge.example.org"),
        "$.experiment.model.code.forge",
    ),
    (
        "URL as an option value",
        _set("job", "options", 1, "value", value="https://example.org/weights"),
        "$.job.options[1].value",
    ),
    (
        "absolute path as an option value",
        _set("job", "options", 1, "value", value="/data/weights/fusion-a.pth"),
        "$.job.options[1].value",
    ),
    (
        "path after an equals sign as an option value",
        _set("job", "options", 1, "value", value="root=/data/x"),
        "$.job.options[1].value",
    ),
    (
        "home path inside an option value",
        _set("job", "options", 1, "value", value="see ~/w"),
        "$.job.options[1].value",
    ),
    (
        "network share as an option value",
        _set("job", "options", 1, "value", value="\\\\fileserver\\share\\w.pth"),
        "$.job.options[1].value",
    ),
    (
        "numeric address with a port as an option value",
        _set("job", "options", 1, "value", value="192.0.2.1:8080"),
        "$.job.options[1].value",
    ),
    (
        "path after a space as the GPU",
        _set("run", "hardware", "gpu", value="copied from /home/x/w"),
        "$.run.hardware.gpu",
    ),
    (
        "path after a bar in the constraint",
        _set("job", "slurm", "constraint", value="gpu-a|/data/x/w"),
        "$.job.slurm.constraint",
    ),
    (
        "path after an equals sign in an override value",
        _set(*_OVERRIDE, "value", value=["nms", "root=/data/x"]),
        "$.experiment.config.overrides[0].value[1]",
    ),
    (
        "path after a space in a binding",
        _set(*_BINDING, "relative", value="runs /home/x/w"),
        "$.job.bindings[0].relative",
    ),
    (
        "parent segment after a space in a binding",
        _set(*_BINDING, "relative", value=" ../fusion-a.pth"),
        "$.job.bindings[0].relative",
    ),
    (
        "parent segment before a final space in a binding",
        _set(*_BINDING, "relative", value="weights/.. "),
        "$.job.bindings[0].relative",
    ),
    (
        "parent segment with spaces around it in a binding",
        _set(*_BINDING, "relative", value="weights/ .. /fusion-a.pth"),
        "$.job.bindings[0].relative",
    ),
    (
        "file name that is a parent segment after a space",
        _set(*_BINDING, "file_name", value=" .."),
        "$.job.bindings[0].file_name",
    ),
    (
        "file name that ends in a space",
        _set(*_BINDING, "file_name", value="fusion-a.pth "),
        "$.job.bindings[0].file_name",
    ),
    (
        "binding name over the length limit",
        _set(*_BINDING, "name", value="o" * 129),
        "$.job.bindings[0].name",
    ),
    (
        "absolute path in a binding",
        _set(*_BINDING, "relative", value="/data/weights/fusion-a.pth"),
        "$.job.bindings[0].relative",
    ),
    (
        "home path in a binding",
        _set(*_BINDING, "relative", value="~/weights/fusion-a.pth"),
        "$.job.bindings[0].relative",
    ),
    (
        "drive letter in a binding",
        _set(*_BINDING, "relative", value="C:/weights/fusion-a.pth"),
        "$.job.bindings[0].relative",
    ),
    (
        "parent segment in a binding",
        _set(*_BINDING, "relative", value="weights/../fusion-a.pth"),
        "$.job.bindings[0].relative",
    ),
    (
        "path as a binding's file name",
        _set(*_BINDING, "file_name", value="weights/fusion-a.pth"),
        "$.job.bindings[0].file_name",
    ),
    (
        "binding name with a dot",
        _set(*_BINDING, "name", value="option.net"),
        "$.job.bindings[0].name",
    ),
    ("unknown binding kind", _set(*_BINDING, "kind", value="socket"), "$.job.bindings[0].kind"),
    ("unknown binding role", _set(*_BINDING, "role", value="home"), "$.job.bindings[0].role"),
    (
        "parent segment in a version 1 path",
        _set("paths", 0, "relative", value="../fusion-a.pth"),
        "$.paths[0].relative",
    ),
    (
        "options as an object keyed by option name",
        _set("job", "options", value={"max_tokens": "64"}),
        "$.job.options",
    ),
    (
        "override path as a dotted string",
        _set(*_OVERRIDE, "path", value="model.args.max_tokens"),
        "$.experiment.config.overrides[0].path",
    ),
    (
        "override value as an object",
        _set(*_OVERRIDE, "value", value={"max_tokens": 64}),
        "$.experiment.config.overrides[0].value",
    ),
    (
        "noise settings as an object",
        _set("run", "trained_with_noise", value={"xyz_std": 0.2}),
        "$.run.trained_with_noise",
    ),
    (
        "timing under a name the format does not own",
        _set("run", "timings", "tokenize_s", value=1.0),
        "$.run.timings.tokenize_s",
    ),
    ("missing timing", _drop("run", "timings", "wall_s"), "$.run.timings.wall_s"),
    ("wrong status", _set("run", "status", value="finished"), "$.run.status"),
    (
        "job id with letters",
        _set("run", "scheduler", "job_id", value="1000001_4"),
        "$.run.scheduler.job_id",
    ),
    ("negative count", _set("run", "counts", "frames_run", value=-1), "$.run.counts.frames_run"),
    ("time in minutes", _set("job", "slurm", "time", value="30"), "$.job.slurm.time"),
    ("time without seconds", _set("job", "slurm", "time", value="04:00"), "$.job.slurm.time"),
    ("time with a unit", _set("job", "slurm", "time", value="4h"), "$.job.slurm.time"),
    ("run id with a space", _set("job", "run_id", value="fusion a"), "$.job.run_id"),
    ("run id that ends in a line feed", _set("job", "run_id", value="fusion-a\n"), "$.job.run_id"),
    (
        "partition that ends in a line feed",
        _set("job", "slurm", "partition", value="gpu\n"),
        "$.job.slurm.partition",
    ),
    (
        "constraint with a second line",
        _set("job", "slurm", "constraint", value="gpu-a\n#SBATCH --wrap=x"),
        "$.job.slurm.constraint",
    ),
    (
        "time that ends in a line feed",
        _set("job", "slurm", "time", value="00:30:00\n"),
        "$.job.slurm.time",
    ),
    (
        "option value with a control character",
        _set("job", "options", 1, "value", value="64\t"),
        "$.job.options[1].value",
    ),
    (
        "partition with a delete character",
        _set("job", "slurm", "partition", value="gpu\x7f"),
        "$.job.slurm.partition",
    ),
    (
        "GRES with a C1 control character",
        _set("job", "slurm", "gres", value="gpu:1\x85"),
        "$.job.slurm.gres",
    ),
    (
        "option value with a line separator",
        _set("job", "options", 1, "value", value="64\u2028"),
        "$.job.options[1].value",
    ),
    (
        "relative path with a delete character",
        _set(*_BINDING, "relative", value="weights/fusion-a\x7f.pth"),
        "$.job.bindings[0].relative",
    ),
    (
        "scratch segment that ends in a line feed",
        _set("job", "slurm", "scratch_template", value=["scratch\n"]),
        "$.job.slurm.scratch_template[0]",
    ),
    (
        "scratch template as a path",
        _set("job", "slurm", "scratch_template", value="/scratch/$USER/$SLURM_JOB_ID"),
        "$.job.slurm.scratch_template",
    ),
    (
        "scratch segment with a separator",
        _set("job", "slurm", "scratch_template", value=["scratch/$USER"]),
        "$.job.slurm.scratch_template[0]",
    ),
    (
        "scratch segment that climbs",
        _set("job", "slurm", "scratch_template", value=["scratch", ".."]),
        "$.job.slurm.scratch_template[1]",
    ),
    (
        "empty scratch template",
        _set("job", "slurm", "scratch_template", value=[]),
        "$.job.slurm.scratch_template",
    ),
    (
        "class label with an at sign",
        _set(*_SUMMARY_ROW, "scores", 0, "classes", 0, "category", value="AP@0.5"),
        "$.results.summary.rows[0].scores[0].classes[0].category",
    ),
    (
        "score above 1",
        _set(*_SUMMARY_ROW, "scores", 0, "map_all", value=1.5),
        "$.results.summary.rows[0].scores[0].map_all",
    ),
    ("no scores", _set(*_SUMMARY_ROW, "scores", value=[]), "$.results.summary.rows[0].scores"),
    ("md5 that is not hex", _set("checkpoint", "md5", value="md5:0f0f"), "$.checkpoint.md5"),
    ("job flags without force", _drop("job", "flags", "force"), "$.job.flags.force"),
    (
        "force that is not a boolean",
        _set("job", "flags", "force", value="yes"),
        "$.job.flags.force",
    ),
    ("job header without an estimate", _drop("job", "slurm", "estimate"), "$.job.slurm.estimate"),
    (
        "estimate without a model",
        _set("job", "slurm", "estimate", "models", value=[]),
        "$.job.slurm.estimate.models",
    ),
    (
        "estimate from a source the format does not name",
        _set("job", "slurm", "estimate", "models", 0, "source", value="guess"),
        "$.job.slurm.estimate.models[0].source",
    ),
    (
        "estimate with negative seconds",
        _set("job", "slurm", "estimate", "models", 0, "staging_s", value=-1.0),
        "$.job.slurm.estimate.models[0].staging_s",
    ),
    (
        "estimate without a sample count",
        _drop("job", "slurm", "estimate", "samples"),
        "$.job.slurm.estimate.samples",
    ),
    ("job header without own_gres", _drop("job", "slurm", "own_gres"), "$.job.slurm.own_gres"),
    (
        "job header without own_constraint",
        _drop("job", "slurm", "own_constraint"),
        "$.job.slurm.own_constraint",
    ),
    (
        "own_constraint that is not a boolean",
        _set("job", "slurm", "own_constraint", value="yes"),
        "$.job.slurm.own_constraint",
    ),
    ("text that is too long", _set("run", "eval_noise", value="n" * 2049), "$.run.eval_noise"),
]


@pytest.mark.parametrize(
    ("change", "path"), [case[1:] for case in REFUSED], ids=[case[0] for case in REFUSED]
)
def test_both_validators_refuse_and_name_the_field(
    change: Callable[[Capsule], None], path: str
) -> None:
    document = capsule()
    change(document)
    by_hand = cards.validate_card(document)
    assert any(_names(problem, path) for problem in by_hand), by_hand
    by_jsonschema = _schema_problems(document)
    assert any(_names(problem, path) for problem in by_jsonschema), by_jsonschema


def test_optional_keys_and_nullable_blocks_are_accepted_by_both_validators() -> None:
    document = capsule()
    del document["checkpoint"]["md5"]  # optional outside the experiment, as in version 1
    document["metrics"]["by_scene"] = {"scene_a": {"format": "coperceive-eval"}}
    assert cards.validate_card(document) == []
    assert _schema_problems(document) == []
    document["job"] = None
    document["results"]["summary"] = None
    document["experiment"]["model"]["code"] = None
    document["run"]["outputs"]["boxes"] = None
    document["run"]["trained_with_noise"] = None
    assert cards.validate_card(document) == []
    assert _schema_problems(document) == []


def test_values_the_string_rules_must_keep_accepting() -> None:
    document = capsule()
    # Four numbers with dots are a version here; the schema cannot tell them from an address.
    document["experiment"]["model"]["plugin_version"] = "1.2.3.4"
    document["job"]["slurm"]["modules"] = ["compiler/12.2", "mpi/4.1-compiler-12.2"]
    document["job"]["slurm"]["gres"] = "gpu:model-a:1"
    document["job"]["slurm"]["constraint"] = "(gpu-a|gpu-b)&fast"
    document["run"]["eval_noise"] = "pose: 0.2 m, about 1/5 of a cell"
    document["paths"][0]["relative"] = "weights (copy)/fusion a.pth"
    longest = "o" * 64
    document["job"]["options"][0] = {"name": longest, "value": {"binding": f"option-{longest}"}}
    document["job"]["bindings"][0]["name"] = f"option-{longest}"
    assert cards.validate_card(document) == []
    assert _schema_problems(document) == []


@pytest.mark.parametrize("block", BLOCKS)
def test_standalone_validators_accept_each_block_and_refuse_a_broken_one(block: str) -> None:
    validate: Callable[[object], list[str]] = getattr(cards, f"validate_{block}")
    whole = _schema()
    standalone = {"$ref": f"#/$defs/{block}", "$defs": whole["$defs"]}
    good = capsule()[block]
    assert validate(good) == []
    assert _schema_problems(good, standalone) == []
    broken = capsule()[block]
    broken["extra"] = 1
    assert validate(broken) == ["$.extra: is not part of the repro card"]
    assert any(_names(problem, "$.extra") for problem in _schema_problems(broken, standalone))
    assert validate("not an object") == ["$: unexpected type"]


def test_standalone_validators_name_the_field_inside_a_block() -> None:
    experiment = capsule()["experiment"]
    del experiment["seeds"]["fault"]
    assert cards.validate_experiment(experiment) == ["$.seeds.fault: is required"]
    job = capsule()["job"]
    job["bindings"][0]["relative"] = "/data/weights/fusion-a.pth"
    assert [p.split(":")[0] for p in cards.validate_job(job)] == ["$.bindings[0].relative"]
    # Inside a card the job may be null; a job spec on its own may not.
    assert cards.validate_job(None) == [
        "$: the job spec is null. Only the job field of a card may be null; "
        "a job spec on its own must be the job object."
    ]
    assert cards.validate_results({"summary": None}) == []
    assert cards.validate_run(None) == ["$: unexpected type"]


def test_a_version_3_document_is_an_envelope_only() -> None:
    later = {"schema": "coperceive-repro-card", "schema_version": 3, "anything": {"at": "all"}}
    assert cards.validate_card(later) == []
    assert cards.validate_card({**later, "schema": "something-else"}) == [
        "schema must be 'coperceive-repro-card'"
    ]
    assert cards.validate_card({**later, "schema_version": 0}) == [
        "schema_version 0 is older than 1"
    ]


FRAGMENTS: list[tuple[dict[str, object], object, object]] = [
    ({"type": "string", "maxLength": 3}, "abc", "abcd"),
    ({"type": "array", "minItems": 1}, [1], []),
    ({"type": "array", "maxItems": 2}, [1, 2], [1, 2, 3]),
    ({"type": "number", "minimum": 0.5}, 0.5, 0.25),
    ({"type": "number", "maximum": 1}, 1.0, 1.5),
    ({"type": ["number", "null"], "minimum": 0}, None, -0.1),
    ({"type": "integer", "minimum": 1, "maximum": 8}, 8, 9),
    ({"type": "number", "minimum": 0}, 0, True),
]


@pytest.mark.parametrize(("fragment", "good", "bad"), FRAGMENTS)
def test_new_checker_keywords_agree_with_jsonschema(
    fragment: dict[str, object], good: object, bad: object
) -> None:
    schema: Capsule = {"type": "object", "properties": {"field": fragment}}
    for value, accepted in ((good, True), (bad, False)):
        document = {"schema_version": 1, "field": value}
        problems = cards.validate_card(document, schema)
        assert (problems == []) is accepted, problems
        assert (_schema_problems(document, schema) == []) is accepted
        assert all(problem.startswith("$.field:") for problem in problems)
