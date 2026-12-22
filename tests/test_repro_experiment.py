# SPDX-License-Identifier: Apache-2.0
# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportPrivateUsage=false
"""The capsule's experiment, run and job dataclasses, its content-derived ids, and the rules
across fields that the card check applies.

The fixture is the synthetic capsule of ``tests/test_repro_capsule.py``. No name, hash or
score in it comes from a real run.
"""

from __future__ import annotations

import getpass
import hashlib
import json
import re
import socket
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
from coperceive.bundle.format import BundleError
from coperceive.bundle.open import _validate_json
from coperceive.cli import main
from coperceive.evaluation.predictions import PredictionBox, write_run
from coperceive.evaluation.report import aggregate, collect, outputs_of
from coperceive.repro import schema as cards
from coperceive.repro.capsule import (
    canonical_json,
    capsule_problems,
    card_id,
    experiment_id,
    scene_ids_sha256,
)
from coperceive.repro.experiment import (
    Binding,
    BindingRef,
    Experiment,
    JobOption,
    JobSpec,
    Override,
    PresetRef,
    Repository,
    Row,
    RunRecord,
    scratch_segments,
    scratch_text,
)
from coperceive.repro.export import check_card
from coperceive.repro.schema import ReproError
from coperceive.store import write_scene

from tests.cooperative import cooperative_scene
from tests.eval_fixture import synthetic_predictions
from tests.test_repro_capsule import COMMIT_PLUGIN, _digest, _schema, _schema_problems, capsule
from tests.test_repro_card import RUN_ID, _evaluated_run

Capsule = dict[str, Any]
Change = Callable[[Capsule], None]


@pytest.fixture(autouse=True)
def fixed_runtime_markers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the account, host and home the leak scan reads from the machine it runs on."""
    monkeypatch.setattr(getpass, "getuser", lambda: "zz9999")
    monkeypatch.setattr(socket, "gethostname", lambda: "node042.cluster.example")
    monkeypatch.setattr(socket, "getfqdn", lambda: "node042.cluster.example")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: Path("/home/zz9999")))
    monkeypatch.setenv("USER", "zz9999")
    monkeypatch.setenv("LOGNAME", "zz9999")


def _restamp(document: Capsule) -> Capsule:
    """Give ``document`` the ids its content calls for, so a test changes one rule at a time."""
    document["experiment"]["id"] = experiment_id(document["experiment"])
    document["id"] = card_id(document)
    return document


def _standalone(block: str) -> Capsule:
    return {"$ref": f"#/$defs/{block}", "$defs": _schema()["$defs"]}


# -- dataclasses and their JSON ---------------------------------------------------------------


def test_each_block_round_trips_through_its_dataclass_and_both_validators_accept_it() -> None:
    document = capsule()
    experiment = Experiment.from_json(document["experiment"])
    run = RunRecord.from_json(document["run"])
    job = JobSpec.from_json(document["job"])
    produced = {"experiment": experiment.to_json(), "run": run.to_json(), "job": job.to_json()}
    for block, written in produced.items():
        assert written == document[block]
        assert getattr(cards, f"validate_{block}")(written) == []
        assert _schema_problems(written, _standalone(block)) == []
    assert Experiment.from_json(produced["experiment"]) == experiment
    assert RunRecord.from_json(produced["run"]) == run
    assert JobSpec.from_json(produced["job"]) == job
    assert experiment.problems() == run.problems() == job.problems() == []


def test_values_come_back_as_the_types_the_dataclasses_name() -> None:
    document = capsule()
    job = JobSpec.from_json(document["job"])
    assert job.kind == "model-run" and job.flags.force is False
    assert job.options[0] == JobOption("checkpoint", BindingRef("option-checkpoint"))
    assert job.options[1] == JobOption("max_tokens", "64")
    assert job.scene_ids == ("scene_a", "scene_b") and job.agents is None
    assert job.slurm.scratch_template == ("scratch", "$USER", "$SLURM_JOB_ID")
    assert job.bindings[2] == Binding(name="python", kind="interpreter", file_name="python")
    experiment = Experiment.from_json(document["experiment"])
    assert experiment.model.code == Repository(
        "github", "example-lab", "example-fusion", COMMIT_PLUGIN
    )
    assert experiment.config.overrides[0] == Override(("model", "args", "max_tokens"), 64)
    assert experiment.config.overrides[1].value == [3.9, 1.6, 1.56]
    assert experiment.eval.preset == PresetRef("bev-default", _digest("preset"))
    assert experiment.fault == document["perturbation"]
    run = RunRecord.from_json(document["run"])
    assert run.outputs.boxes is not None and [box.rows for box in run.outputs.boxes] == [170, 150]
    assert run.trained_with_noise == (
        Row("async", True),
        Row("async_mode", "sim"),
        Row("xyz_std", 0.2),
    )
    assert run.timings.wall_s == 80.25 and run.scheduler.job_id == "1000001"


def test_facts_that_are_not_known_round_trip_as_none() -> None:
    document = capsule()
    block = document["experiment"]
    block["model"]["code"] = None
    block["fault"] = None
    block["eval"]["preset"] = None
    block["split"]["scene_ids"] = None
    block["id"] = experiment_id(block)
    experiment = Experiment.from_json(block)
    assert experiment.model.code is None and experiment.fault is None
    assert experiment.eval.preset is None and experiment.split.scene_ids is None
    assert experiment.to_json() == block
    document["run"]["outputs"]["boxes"] = None
    document["run"]["trained_with_noise"] = None
    run = RunRecord.from_json(document["run"])
    assert run.outputs.boxes is None and run.trained_with_noise is None
    assert run.to_json() == document["run"]


def test_a_number_is_never_converted_on_the_way_through() -> None:
    """``64`` and ``64.0`` are different canonical JSON, so a round trip keeps which it was."""
    document = capsule()
    document["run"]["timings"]["staging_s"] = 4
    run = RunRecord.from_json(document["run"])
    assert type(run.timings.staging_s) is int
    assert canonical_json(run.to_json()) == canonical_json(document["run"])


def test_to_json_refuses_a_value_the_schema_refuses_and_names_the_field() -> None:
    document = capsule()
    job = JobSpec.from_json(document["job"])
    late = replace(job, slurm=replace(job.slurm, time="30"))
    assert [problem.split(":")[0] for problem in late.problems()] == ["$.slurm.time"]
    with pytest.raises(ReproError, match=r"job spec does not fit.*\$\.slurm\.time"):
        late.to_json()
    experiment = Experiment.from_json(document["experiment"])
    with_path = replace(
        experiment, checkpoint=replace(experiment.checkpoint, file_name="/data/weights/a.pth")
    )
    with pytest.raises(ReproError, match=r"\$\.checkpoint\.file_name"):
        with_path.to_json()
    run = RunRecord.from_json(document["run"])
    with pytest.raises(ReproError, match=r"\$\.status"):
        replace(run, status="running").to_json()
    two = replace(run, status="running", run_id="a/b")
    assert len(two.problems()) == 2
    with pytest.raises(ReproError, match=r"and 1 more"):
        two.to_json()


def test_from_json_refuses_what_the_schema_refuses() -> None:
    job = capsule()["job"]
    job["extra"] = 1
    with pytest.raises(ReproError, match=r"\$\.extra: is not part of the repro card"):
        JobSpec.from_json(job)
    with pytest.raises(ReproError, match="the job spec is null"):
        JobSpec.from_json(None)
    experiment = capsule()["experiment"]
    del experiment["seeds"]["fault"]
    with pytest.raises(ReproError, match=r"\$\.seeds\.fault: is required"):
        Experiment.from_json(experiment)
    with pytest.raises(ReproError, match="unexpected type"):
        RunRecord.from_json("not an object")


def test_from_json_refuses_an_experiment_whose_id_is_not_its_content() -> None:
    block = capsule()["experiment"]
    block["seeds"]["fault"] = 4
    with pytest.raises(ReproError, match="its content gives exp-[a-f0-9]{12}"):
        Experiment.from_json(block)


@pytest.mark.parametrize("number", [float("nan"), float("inf")], ids=["nan", "inf"])
def test_a_number_that_is_not_finite_is_a_problem_in_each_block_and_gets_no_id(
    number: float,
) -> None:
    """Python would write ``NaN`` or ``Infinity``, which is not JSON: no file, and no id."""
    document = capsule()
    words = r": is (nan|inf), which is not a finite number and so not JSON"
    run = RunRecord.from_json(document["run"])
    late = replace(run, timings=replace(run.timings, wall_s=number))
    assert [problem.split(":")[0] for problem in late.problems()] == ["$.timings.wall_s"]
    with pytest.raises(ReproError, match=r"run does not fit.*\$\.timings\.wall_s" + words):
        late.to_json()
    noisy = replace(run, trained_with_noise=(Row("xyz_std", number),))
    assert [problem.split(":")[0] for problem in noisy.problems()] == [
        "$.trained_with_noise[0].value"
    ]
    experiment = Experiment.from_json(document["experiment"])
    config = replace(experiment.config, overrides=(Override(("a",), number),))
    odd = replace(experiment, config=config)
    assert [problem.split(":")[0] for problem in odd.problems()] == ["$.config.overrides[0].value"]
    with pytest.raises(ReproError, match=r"\$\.config\.overrides\[0\]\.value" + words):
        odd.to_json()
    with pytest.raises(ReproError, match="experiment block cannot be written as canonical JSON"):
        _ = odd.id
    job = JobSpec.from_json(document["job"])
    slow = replace(job, flags=replace(job.flags, run_timeout_s=number))
    assert [problem.split(":")[0] for problem in slow.problems()] == ["$.flags.run_timeout_s"]
    with pytest.raises(ReproError, match=r"\$\.flags\.run_timeout_s" + words):
        slow.to_json()


def test_a_value_that_is_not_json_is_a_problem_of_the_block_and_never_a_type_error() -> None:
    document = capsule()
    experiment = Experiment.from_json(document["experiment"])
    odd = replace(experiment, fault={"seed": 3, "agents": {1, 2}})
    assert odd.problems() == ["$.fault.agents: is not a JSON value (set)"]
    with pytest.raises(ReproError, match=r"\$\.fault\.agents: is not a JSON value \(set\)"):
        odd.to_json()
    with pytest.raises(ReproError, match="experiment block cannot be written as canonical JSON"):
        _ = odd.id
    # A key that is not text stays what it is, so it is found and not turned into text.
    keyed = replace(experiment, fault={"seed": 3, "offsets": {1: 0.5}})
    assert keyed.problems() == ["$.fault.offsets: key is not a string"]
    with pytest.raises(ReproError, match=r"\$\.fault\.offsets: key is not a string"):
        keyed.to_json()
    run = RunRecord.from_json(document["run"])
    rows = replace(run, trained_with_noise=(Row("ranges", {1, 2}),))
    assert rows.problems()[0] == "$.trained_with_noise[0].value: is not a JSON value (set)"
    with pytest.raises(ReproError, match=r"is not a JSON value \(set\)"):
        rows.to_json()
    job = JobSpec.from_json(document["job"])
    raw = replace(job, scene_ids=cast(Any, ("scene_a", b"scene_b")))
    assert raw.problems()[0] == "$.scene_ids[1]: is not a JSON value (bytes)"
    with pytest.raises(ReproError, match=r"\$\.scene_ids\[1\]: is not a JSON value \(bytes\)"):
        raw.to_json()


def test_canonical_json_refuses_what_json_cannot_hold_and_names_what_was_hashed() -> None:
    for value in (float("nan"), float("-inf"), {"a": {1, 2}}, {"a": [1.0, float("inf")]}):
        with pytest.raises(ReproError, match="The value cannot be written as canonical JSON"):
            canonical_json(value)
    with pytest.raises(ReproError, match="The card cannot be written as canonical JSON"):
        card_id({"schema_version": 2, "x": float("nan")})
    with pytest.raises(ReproError, match="The experiment block cannot be written"):
        experiment_id({"fault": {"seed": float("inf")}})


def test_a_capsule_with_a_number_that_is_not_finite_is_refused() -> None:
    """A JSON reader in Python accepts the token ``NaN``; no other reader does."""
    document = capsule()
    document["metrics"]["by_scene"] = json.loads('{"scene_a": {"ap": NaN}}')
    problem = "$.metrics.by_scene.scene_a.ap: is nan, which is not a finite number and so not JSON"
    assert cards.validate_card(document) == [problem]
    assert check_card(document) == [problem]
    for block in ("experiment", "run", "job", "results"):
        assert getattr(cards, f"validate_{block}")({"x": float("inf")})[0] == (
            "$.x: is inf, which is not a finite number and so not JSON"
        )
    # Version 1 is frozen: its check does not change.
    card = capsule()
    for key in ("experiment", "run", "job", "results"):
        del card[key]
    card["schema_version"] = 1
    del card["checkpoint"]["md5"]
    card["metrics"]["by_scene"] = json.loads('{"scene_a": {"ap": NaN}}')
    assert cards.validate_card(card) == []


@pytest.mark.parametrize(
    ("template", "segments"),
    [
        ("/scratch/$USER/$SLURM_JOB_ID", ("scratch", "$USER", "$SLURM_JOB_ID")),
        ("/local/${SLURM_JOB_ID}", ("local", "${SLURM_JOB_ID}")),
    ],
)
def test_a_scratch_template_and_its_segments_stand_for_the_same_folder(
    template: str, segments: tuple[str, ...]
) -> None:
    assert scratch_segments(template) == segments
    assert scratch_text(segments) == template


def test_a_scratch_template_without_a_leading_slash_has_no_segments() -> None:
    assert scratch_segments("scratch/$SLURM_JOB_ID") is None
    # A doubled or a final slash gives an empty segment, which the schema then refuses.
    assert scratch_segments("/scratch//$SLURM_JOB_ID/") == ("scratch", "", "$SLURM_JOB_ID", "")


# -- ids --------------------------------------------------------------------------------------


def test_an_id_is_12_hex_digits_of_the_sha256_of_canonical_json() -> None:
    document = capsule()
    body = {key: value for key, value in document["experiment"].items() if key != "id"}
    text = json.dumps(body, sort_keys=True, separators=(",", ":"))
    assert canonical_json(body) == text
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    assert experiment_id(document["experiment"]) == f"exp-{digest[:12]}"
    whole = {k: v for k, v in document.items() if k not in ("id", "created_utc")}
    digest = hashlib.sha256(canonical_json(whole).encode("utf-8")).hexdigest()
    assert card_id(document) == f"card-{digest[:12]}"
    # Sorted keys, no white space, and a character outside ASCII as an escape.
    escaped = canonical_json({"b": [1, 2.5, None], "a": "\u00e9"})
    assert escaped == '{"a":"\\u00e9","b":[1,2.5,null]}'


def test_the_same_content_gives_the_same_id_whatever_the_key_order_and_white_space() -> None:
    document = capsule()
    backwards = dict(reversed(list(document["experiment"].items())))
    assert list(backwards) != list(document["experiment"])
    assert experiment_id(backwards) == experiment_id(document["experiment"])
    pretty = json.loads(json.dumps(document, indent=8, sort_keys=True))
    compact = json.loads(json.dumps(document, separators=(",", ":")))
    assert card_id(pretty) == card_id(compact) == card_id(document) == document["id"]
    assert experiment_id(capsule()["experiment"]) == document["experiment"]["id"]
    assert re.fullmatch(r"exp-[a-f0-9]{12}", document["experiment"]["id"])
    assert re.fullmatch(r"card-[a-f0-9]{12}", document["id"])
    assert Experiment.from_json(document["experiment"]).id == document["experiment"]["id"]


def _at(*keys: Any, value: object) -> Change:
    def change(block: Capsule) -> None:
        target: Any = block
        for key in keys[:-1]:
            target = target[key]
        target[keys[-1]] = value

    return change


EXPERIMENT_CHANGES: list[tuple[str, Change]] = [
    ("the fault seed", _at("seeds", "fault", value=4)),
    ("the checkpoint md5", _at("checkpoint", "md5", value="1e" * 16)),
    ("an override value", _at("config", "overrides", 0, "value", value=65)),
    ("an integer written as a float", _at("config", "overrides", 0, "value", value=64.0)),
    ("the order of the scenes", _at("split", "scene_ids", value=["scene_b", "scene_a"])),
    ("the fault spec", _at("fault", value=None)),
    ("the preset", _at("eval", "preset", value=None)),
    ("the model key", _at("model", "key", value="fusion-b")),
]


@pytest.mark.parametrize(
    ("label", "change"), EXPERIMENT_CHANGES, ids=[c[0] for c in EXPERIMENT_CHANGES]
)
def test_a_changed_field_changes_the_experiment_id_and_the_card_id(
    label: str, change: Change
) -> None:
    document = capsule()
    before = (experiment_id(document["experiment"]), card_id(document))
    change(document["experiment"])
    assert experiment_id(document["experiment"]) != before[0], label
    assert card_id(document) != before[1], label


def test_the_card_id_covers_everything_except_the_id_and_the_time_it_was_written() -> None:
    document = capsule()
    before = card_id(document)
    document["created_utc"] = "2027-01-01T00:00:00Z"
    document["id"] = "card-000000000000"
    assert card_id(document) == before
    document["run"]["counts"]["cache_hits"] = 1
    after_run = card_id(document)
    assert after_run != before
    document["experiment"]["id"] = "exp-000000000000"
    assert card_id(document) != after_run
    # The experiment id covers the experiment block only.
    assert experiment_id(document["experiment"]) == capsule()["experiment"]["id"]


def test_the_scene_id_hash_is_over_the_sorted_ids_one_per_line() -> None:
    expected = hashlib.sha256(b"scene_a\nscene_b\n").hexdigest()
    assert scene_ids_sha256(["scene_b", "scene_a"]) == expected
    assert scene_ids_sha256(("scene_a", "scene_b")) == expected
    assert capsule()["experiment"]["split"]["scene_ids_sha256"] == expected


# -- what the schema cannot say ---------------------------------------------------------------


def _other_binding(document: Capsule) -> None:
    document["job"]["options"][0]["value"]["binding"] = "option-other"


def _binding_twice(document: Capsule) -> None:
    document["job"]["bindings"].append(dict(document["job"]["bindings"][0]))


def _summary_and_scores_both_absent(document: Capsule) -> None:
    document["results"]["summary"] = None


def _stale_experiment_id(document: Capsule) -> None:
    document["experiment"]["seeds"]["fault"] = 4  # no other field repeats this one
    document["id"] = card_id(document)


def _stale_card_id(document: Capsule) -> None:
    document["run"]["counts"]["cache_hits"] = 1


def _one_written_as_true(document: Capsule) -> None:
    """Equal to Python, and two different contents to an id."""
    document["experiment"]["fault"]["max_agents"] = 1
    document["perturbation"]["max_agents"] = True


# (what is broken, the change, whether the ids are stamped again after it, words of the problem)
CROSS_FIELD: list[tuple[str, Change, bool, str]] = [
    ("an option's binding is not listed", _other_binding, True, "names the binding option-other"),
    ("a binding name is listed twice", _binding_twice, True, "option-checkpoint more than once"),
    (
        "the job spec is another run's",
        _at("job", "run_id", value="another-run"),
        True,
        "job.run_id is another-run and run.run_id is fusion-a-test-01",
    ),
    (
        "checkpoint sha256",
        _at("checkpoint", "sha256", value=_digest("another file")),
        True,
        "checkpoint.sha256 and experiment.checkpoint.sha256",
    ),
    (
        "checkpoint md5",
        _at("checkpoint", "md5", value="1e" * 16),
        True,
        "checkpoint.md5 and experiment.checkpoint.md5",
    ),
    (
        "checkpoint file name",
        _at("checkpoint", "file_name", value="fusion-b.pth"),
        True,
        "checkpoint.file_name and experiment.checkpoint.file_name",
    ),
    (
        "checkpoint size",
        _at("checkpoint", "size_bytes", value=7),
        True,
        "checkpoint.size_bytes and experiment.checkpoint.size_bytes",
    ),
    (
        "perturbation",
        _at("perturbation", "seed", value=4),
        True,
        "perturbation and experiment.fault",
    ),
    (
        "perturbation with an integer written as a float",
        _at("perturbation", "seed", value=3.0),
        True,
        "perturbation and experiment.fault",
    ),
    (
        "perturbation with the number 1 written as true",
        _one_written_as_true,
        True,
        "perturbation and experiment.fault",
    ),
    (
        "scene ids",
        _at("split", "scene_ids", value=["scene_a"]),
        True,
        "split.scene_ids and experiment.split.scene_ids",
    ),
    (
        "scene count",
        _at("experiment", "split", "scene_count", value=3),
        True,
        "scene_count is 3, but scene_ids lists 2 scenes",
    ),
    (
        "scene id hash",
        _at("experiment", "split", "scene_ids_sha256", value=_digest("other ids")),
        True,
        "scene_ids_sha256 is not the hash of the scene ids",
    ),
    (
        "no per-scene scores and no summary",
        _summary_and_scores_both_absent,
        True,
        "metrics.by_scene is left out and results.summary is null",
    ),
    ("experiment id", _stale_experiment_id, False, "experiment.id is exp-"),
    ("card id", _stale_card_id, False, "id is card-"),
]


@pytest.mark.parametrize(
    ("label", "change", "restamp", "words"), CROSS_FIELD, ids=[c[0] for c in CROSS_FIELD]
)
def test_the_card_check_refuses_what_the_schema_cannot_say(
    label: str, change: Change, restamp: bool, words: str
) -> None:
    document = capsule()
    assert check_card(document) == []
    change(document)
    if restamp:
        _restamp(document)
    assert cards.validate_card(document) == [], label  # the schema alone still accepts it
    problems = check_card(document)
    assert len(problems) == 1, problems
    assert words in problems[0]
    assert problems == capsule_problems(document)
    # Every problem says what the user can do.
    assert "xport the capsule" in problems[0] or "build the experiment" in problems[0]


def test_an_id_problem_names_the_id_the_content_gives() -> None:
    document = capsule()
    document["run"]["counts"]["cache_hits"] = 1
    (problem,) = check_card(document)
    assert f"id is {document['id']}" in problem and card_id(document) in problem


def test_a_scene_id_that_is_half_a_surrogate_pair_gets_an_answer_not_an_encoding_error() -> None:
    """JSON can hold ``"\\ud800"``; the rule for a name accepts it; UTF-8 has no bytes for it."""
    lone = json.loads('"\\ud800"')
    assert scene_ids_sha256([lone]) == hashlib.sha256(b"\xed\xa0\x80\n").hexdigest()
    document = capsule()
    document["split"]["scene_ids"] = ["scene_a", lone]
    document["experiment"]["split"]["scene_ids"] = ["scene_a", lone]
    document["experiment"]["split"]["scene_ids_sha256"] = scene_ids_sha256(["scene_a", lone])
    assert cards.validate_card(_restamp(document)) == []
    assert check_card(document) == []
    document["experiment"]["split"]["scene_ids_sha256"] = _digest("other ids")
    (problem,) = check_card(_restamp(document))
    assert "scene_ids_sha256 is not the hash of the scene ids" in problem


def test_opening_a_bundle_refuses_a_capsule_that_breaks_a_rule_across_fields(
    tmp_path: Path,
) -> None:
    """Bundle open checks ``repro/card.json`` with the same card check."""
    card = tmp_path / "repro" / "card.json"
    card.parent.mkdir()
    card.write_text(json.dumps(capsule()), encoding="utf-8")
    _validate_json(tmp_path)  # the consistent capsule opens
    edited = capsule()
    edited["run"]["counts"]["cache_hits"] = 1  # changed after it was written: the id is stale
    assert cards.validate_card(edited) == []
    card.write_text(json.dumps(edited), encoding="utf-8")
    with pytest.raises(BundleError, match="repro card failed its check: id is card-"):
        _validate_json(tmp_path)
    other_run = capsule()
    other_run["job"]["run_id"] = "another-run"
    card.write_text(json.dumps(_restamp(other_run)), encoding="utf-8")
    with pytest.raises(BundleError, match="job.run_id is another-run"):
        _validate_json(tmp_path)


def test_consistent_variants_pass_the_card_check() -> None:
    document = capsule()
    del document["checkpoint"]["md5"]  # optional outside the experiment
    assert check_card(_restamp(document)) == []
    document = capsule()
    document["metrics"]["by_scene"] = {"scene_a": {"format": "coperceive-eval"}}
    document["results"]["summary"] = None
    assert check_card(_restamp(document)) == []
    document = capsule()
    document["job"] = None  # a run on this machine: nothing to check in the job
    assert check_card(_restamp(document)) == []
    document = capsule()
    document["split"]["scene_ids"] = None  # scene names left out, the hashes kept
    document["experiment"]["split"]["scene_ids"] = None
    assert check_card(_restamp(document)) == []
    document = capsule()
    document["metrics"] = None  # a run that was never scored states no score
    document["results"]["summary"] = None
    assert check_card(_restamp(document)) == []


def test_a_card_the_schema_refuses_gets_no_cross_field_check() -> None:
    document = capsule()
    document["job"]["options"] = "not a list"
    document["experiment"]["split"] = None
    problems = check_card(document)
    assert [problem.split(":")[0] for problem in problems] == [
        "$.experiment.split",
        "$.job.options",
    ]


def test_version_1_cards_are_checked_as_before() -> None:
    card = capsule()
    for key in ("experiment", "run", "job", "results"):
        del card[key]
    card["schema_version"] = 1
    del card["checkpoint"]["md5"]
    card["metrics"]["by_scene"] = {}
    assert check_card(card) == []  # a version 1 id is not derived from the content


# -- the summary of a capsule against the scenes' metrics.json files ---------------------------


def _summary_capsule(root: Path, scenes: int = 1) -> Capsule:
    """The fixture capsule with the counts of a run that coperceive scored in ``root``."""
    predictions = root / "predictions"
    rows = collect(root, predictions, RUN_ID)
    thresholds = cast(Sequence[float], rows[0].values["thresholds"])
    document = capsule()
    template = document["results"]["summary"]["rows"][0]
    written: list[Capsule] = []
    for output in [*outputs_of(rows), None]:
        chosen = [row for row in rows if output is None or row.output == output]
        counts = aggregate(chosen, thresholds)
        agent, source = (None, None) if output is None else output
        written.append(
            {
                **template,
                "agent_id": agent,
                "source": source,
                **{name: counts[name] for name in ("gt", "predictions", "tp", "fp", "miss")},
            }
        )
    document["results"]["summary"]["rows"] = written
    document["results"]["summary"]["scenes_evaluated"] = scenes
    return _restamp(document)


def test_a_summary_only_capsule_is_compared_with_the_scenes_metrics(tmp_path: Path) -> None:
    root = _evaluated_run(tmp_path)
    document = _summary_capsule(root)
    assert "by_scene" not in document["metrics"]
    assert len(document["results"]["summary"]["rows"]) >= 2
    assert check_card(document, predictions=root / "predictions", run_id=RUN_ID) == []

    wrong = json.loads(json.dumps(document))
    wrong["results"]["summary"]["rows"][-1]["tp"] += 1
    (problem,) = check_card(_restamp(wrong), predictions=root / "predictions", run_id=RUN_ID)
    assert "counts for all outputs do not match" in problem and "(tp differs)" in problem

    wrong = json.loads(json.dumps(document))
    wrong["results"]["summary"]["rows"][0]["agent_id"] = "nobody"
    (problem,) = check_card(_restamp(wrong), predictions=root / "predictions", run_id=RUN_ID)
    assert "counts for nobody" in problem

    wrong = json.loads(json.dumps(document))
    wrong["results"]["summary"]["scenes_evaluated"] = 2
    (problem,) = check_card(_restamp(wrong), predictions=root / "predictions", run_id=RUN_ID)
    assert "says 2 scenes were scored, but 1 scenes" in problem

    (problem,) = check_card(document, predictions=tmp_path / "elsewhere", run_id=RUN_ID)
    assert "says 1 scenes were scored, but 0 scenes" in problem


def _two_scored_scenes(tmp_path: Path) -> Path:
    """Two synthetic scenes scored in one run. The second has one prediction fewer, so no
    count of the run is simply twice a scene's."""
    root = tmp_path / "scenes"
    boxes: list[PredictionBox] = []
    meta = None
    for scene_id in ("coop_a", "coop_b"):
        scene = replace(cooperative_scene(), scene_id=scene_id)
        write_scene(scene, root / scene_id)
        meta, rows = synthetic_predictions(scene)
        boxes.extend(rows if scene_id == "coop_a" else rows[:-1])
    assert meta is not None
    assert meta.run_id == RUN_ID
    write_run(root / "predictions", RUN_ID, meta, boxes)
    main(["eval", "run", RUN_ID, "--root", str(root)])
    return root


def _scene_predictions(predictions: Path, scene_id: str) -> int:
    """The number of predictions one scene's ``metrics.json`` counts, over its outputs."""
    path = predictions / RUN_ID / scene_id / "metrics.json"
    outputs = json.loads(path.read_text(encoding="utf-8"))["outputs"]
    return sum(output["totals"]["predictions"] for output in outputs)


def test_the_summary_counts_are_the_sums_over_the_scenes(tmp_path: Path) -> None:
    root = _two_scored_scenes(tmp_path)
    predictions = root / "predictions"
    document = _summary_capsule(root, scenes=2)
    rows = document["results"]["summary"]["rows"]
    pooled = rows[-1]
    assert (pooled["agent_id"], pooled["source"]) == (None, None) and len(rows) >= 3
    # The pooled row is the sum of the output rows, and no scene alone gives the run's counts.
    assert pooled["predictions"] == sum(row["predictions"] for row in rows[:-1])
    per_scene = [_scene_predictions(predictions, scene_id) for scene_id in ("coop_a", "coop_b")]
    assert per_scene[0] != per_scene[1] and sum(per_scene) == pooled["predictions"]
    assert check_card(document, predictions=predictions, run_id=RUN_ID) == []

    one_scene = json.loads(json.dumps(document))
    one_scene["results"]["summary"]["rows"][-1]["predictions"] = per_scene[0]
    (problem,) = check_card(_restamp(one_scene), predictions=predictions, run_id=RUN_ID)
    assert "counts for all outputs do not match" in problem and "(predictions differs)" in problem

    one_scene = json.loads(json.dumps(document))
    one_scene["results"]["summary"]["scenes_evaluated"] = 1
    (problem,) = check_card(_restamp(one_scene), predictions=predictions, run_id=RUN_ID)
    assert "says 1 scenes were scored, but 2 scenes" in problem


def test_a_summary_that_leaves_out_a_row_is_refused(tmp_path: Path) -> None:
    root = _two_scored_scenes(tmp_path)
    predictions = root / "predictions"
    document = _summary_capsule(root, scenes=2)
    first = document["results"]["summary"]["rows"][0]

    without_output = json.loads(json.dumps(document))
    del without_output["results"]["summary"]["rows"][0]
    assert cards.validate_card(_restamp(without_output)) == []
    (problem,) = check_card(without_output, predictions=predictions, run_id=RUN_ID)
    assert f"results.summary has no row for {first['agent_id']} {first['source']}" in problem
    assert "export the capsule again" in problem

    without_pooled = json.loads(json.dumps(document))
    del without_pooled["results"]["summary"]["rows"][-1]
    (problem,) = check_card(_restamp(without_pooled), predictions=predictions, run_id=RUN_ID)
    assert "results.summary has no row for all outputs" in problem
