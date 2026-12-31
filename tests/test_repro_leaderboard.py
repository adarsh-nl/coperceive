# SPDX-License-Identifier: Apache-2.0
# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false
"""The leaderboard: the leaderboard form of a capsule, the check, the board and the command.

Every capsule here is synthetic (built from the fixture of tests/test_repro_capsule.py). No
name, hash or score in it comes from a real run.
"""

from __future__ import annotations

import getpass
import json
import socket
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import pytest
from coperceive.cli import main
from coperceive.evaluation.presets import get_preset
from coperceive.evaluation.scoring import config_sha256
from coperceive.repro import leaderboard
from coperceive.repro.capsule import card_id, experiment_id, scene_ids_sha256
from coperceive.repro.export import card_text, check_card
from coperceive.repro.leaderboard import (
    BOARD_FILE,
    CLEARED,
    MAINTAINERS_FILE,
    board_problems,
    board_text,
    build_board,
    capsule_problems,
    check_folder,
    prepare,
)
from coperceive.repro.schema import ReproError

from tests.test_repro_capsule import capsule as exported_fixture

Capsule = dict[str, Any]
ROOT = Path(__file__).resolve().parent.parent
DEFAULT = "coperceive-default-v1"
OPENCOOD = "opencood-style-v1"


@pytest.fixture(autouse=True)
def fixed_runtime_markers(monkeypatch: pytest.MonkeyPatch) -> None:
    """The leak scan looks for the account, host names and home of the machine it runs on."""
    pin_runtime_markers(monkeypatch)


def pin_runtime_markers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(getpass, "getuser", lambda: "zz9999")
    monkeypatch.setattr(socket, "gethostname", lambda: "node042.cluster.example")
    monkeypatch.setattr(socket, "getfqdn", lambda: "node042.cluster.example")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: Path("/home/zz9999")))
    monkeypatch.setenv("USER", "zz9999")
    monkeypatch.setenv("LOGNAME", "zz9999")


def restamp(card: Capsule) -> Capsule:
    """Derive both ids again after a test changed the content."""
    card["experiment"]["id"] = experiment_id(card["experiment"])
    card["id"] = card_id(card)
    return card


#: What an export puts in the two free-form fields: an argument whose value is the
#: root-relative path also listed in ``paths``, and the plugin's own metrics file, copied whole.
ARGUMENT = {"name": "data", "role": "test_data", "value": "synthetic-town/test/scene_a"}
REPORT = {
    "authoritative": False,
    "label": "Pipeline report. Not the coperceive score.",
    "content": {"per_scene": {"scene_b": {"ap": 0.5}}, "data_dir": "synthetic-town/test"},
}


def exported(preset_id: str = DEFAULT, *, key: str = "fusion-a", ap: float = 0.71) -> Capsule:
    """A capsule as ``repro export --capsule`` writes it, scored under a built-in preset:
    no fault, no noise, the mean AP ``ap`` at the first threshold and 0.1 less at each next,
    one data argument and a pipeline report. The run was task 2 of a sweep's job array, so
    every field the leaderboard form clears holds a value."""
    card = exported_fixture()
    card["run"]["run_id"] = card["job"]["run_id"] = "fusion-a-test-0123456789"
    card["run"]["scheduler"]["array_task_id"] = 2
    card["job"]["script_sha256"] = None
    card["job"]["array"] = {
        "kind": "sweep",
        "run_id": "fusion-a-test",
        "task_index": 2,
        "tasks": 4,
        "job_id": "1000000",
        "script_sha256": "ab" * 32,
    }
    card["pipeline"]["arguments"] = [dict(ARGUMENT)]
    card["pipeline_report"] = json.loads(json.dumps(REPORT))
    preset = get_preset(preset_id)
    experiment = card["experiment"]
    experiment["model"]["key"] = key
    experiment["eval"]["preset"] = preset.reference
    experiment["eval"]["config_sha256"] = config_sha256(preset.config)
    experiment["fault"] = None
    experiment["seeds"]["fault"] = None
    card["perturbation"] = None
    card["job"]["perturbation"] = None
    card["run"]["eval_noise"] = "none"
    scores = [
        {
            "threshold": threshold,
            "map_all": round(ap - 0.1 * index, 6),
            "map_model": round(ap - 0.1 * index, 6),
            "classes": [{"category": "vehicle", "ap": round(ap - 0.1 * index, 6)}],
        }
        for index, threshold in enumerate(preset.config.thresholds)
    ]
    for row in card["results"]["summary"]["rows"]:
        row["scores"] = json.loads(json.dumps(scores))
    return restamp(card)


def submitted(preset_id: str = DEFAULT, *, key: str = "fusion-a", ap: float = 0.71) -> Capsule:
    """The leaderboard form of :func:`exported`."""
    return prepare(exported(preset_id, key=key, ap=ap))


def write(folder: Path, card: Capsule, name: str | None = None) -> Path:
    path = folder / "capsules" / (name or f"{card['id']}.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(card_text(card), encoding="utf-8")
    return path


def tables_of(board: dict[str, object]) -> list[dict[str, Any]]:
    return cast(list[dict[str, Any]], board["tables"])


def _field(card: Capsule, field: str) -> object:
    value: Any = card
    for key in field.split("."):
        value = value[key]
    return value


def test_the_leaderboard_form_names_no_site_and_no_scene_and_passes_every_rule() -> None:
    source = exported()
    form = submitted()
    assert capsule_problems(source, form=False) == []
    assert capsule_problems(form) == []
    assert check_card(form) == []
    for field, value in CLEARED:
        assert _field(form, field) == value, field
        assert field in form["unknown"], field
    assert "by_scene" not in form["metrics"]
    # What was run is kept: only the scene names leave the experiment block.
    kept = {k: v for k, v in source["experiment"].items() if k not in ("id", "split")}
    assert {k: v for k, v in form["experiment"].items() if k not in ("id", "split")} == kept
    split = form["experiment"]["split"]
    assert split["scene_count"] == 2
    assert split["scene_ids_sha256"] == source["experiment"]["split"]["scene_ids_sha256"]
    assert form["experiment"]["id"] != source["experiment"]["id"]
    assert form["results"] == source["results"]
    assert source["pipeline"]["arguments"] == [ARGUMENT] and source["pipeline_report"] == REPORT
    assert form["pipeline"]["arguments"] == [] and form["pipeline_report"] is None
    text = card_text(form)
    for name in ("scene_a", "scene_b", "synthetic-town/test", "scratch", "gpu-a"):
        assert name not in text, name


def test_the_capsule_of_a_run_that_had_a_job_of_its_own_takes_the_same_form() -> None:
    """:func:`exported` was one task of a job array. This run was a single Slurm job: its
    capsule has no ``job.array``, no array task and the SHA-256 of its own job script. The
    form clears the job all the same, and says nothing of an array task there never was."""
    card = exported()
    del card["job"]["array"]
    card["job"]["script_sha256"] = "cd" * 32
    card["run"]["scheduler"]["array_task_id"] = None
    assert capsule_problems(restamp(card), form=False) == []
    form = prepare(card)
    assert capsule_problems(form) == [] and check_card(form) == []
    for field, value in CLEARED:
        assert _field(form, field) == value, field
    of_an_array_task = set(cast(list[str], submitted()["unknown"]))
    alone = set(cast(list[str], form["unknown"]))
    assert of_an_array_task - alone == {"run.scheduler.array_task_id"}
    # Which kind of job it was changes neither the experiment nor its scores.
    assert form["experiment"] == submitted()["experiment"]
    assert form["results"] == submitted()["results"]
    assert "cd" * 32 not in card_text(form)


def test_the_leaderboard_form_is_stable_and_preparing_it_again_changes_nothing() -> None:
    form = submitted()
    assert card_text(submitted()) == card_text(form)
    assert card_text(prepare(form)) == card_text(form)


def test_the_capsule_a_run_exports_is_refused_naming_every_site_and_scene_field() -> None:
    card = exported()
    card["metrics"]["by_scene"] = {}
    problems = capsule_problems(restamp(card))
    for field, _ in CLEARED:
        assert any(p.startswith(f"{field} holds a value") for p in problems), field
    assert any(p.startswith("metrics.by_scene lists scores per scene") for p in problems)
    assert all("coperceive repro leaderboard prepare" in p for p in problems)
    assert "by_scene" not in cast(dict[str, object], prepare(card)["metrics"])


def _no_preset(card: Capsule) -> None:
    card["experiment"]["eval"]["preset"] = None


def _unknown_preset(card: Capsule) -> None:
    card["experiment"]["eval"]["preset"]["id"] = "made-up-v1"


def _other_preset_hash(card: Capsule) -> None:
    card["experiment"]["eval"]["preset"]["sha256"] = "0" * 64


def _other_config(card: Capsule) -> None:
    card["experiment"]["eval"]["config_sha256"] = config_sha256(get_preset(OPENCOOD).config)


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (_no_preset, "experiment.eval.preset is null"),
        (_unknown_preset, "experiment.eval.preset.id: unknown evaluation preset 'made-up-v1'"),
        (_other_preset_hash, "experiment.eval.preset.sha256 is 000"),
        (_other_config, "experiment.eval.config_sha256 is not the hash of the config"),
    ],
)
def test_the_preset_lock_refuses_a_preset_that_is_not_built_in_or_not_the_one_scored(
    change: Callable[[Capsule], None], expected: str
) -> None:
    card = submitted()
    change(card)
    problems = capsule_problems(restamp(card))
    assert any(p.startswith(expected) for p in problems), problems
    with pytest.raises(ReproError, match="The leaderboard capsule was not written"):
        prepare(card)


def _partial(card: Capsule) -> None:
    card["run"]["status"] = "partial"


def _one_scene_scored(card: Capsule) -> None:
    card["results"]["summary"]["scenes_evaluated"] = 1


def _one_scene_run(card: Capsule) -> None:
    card["run"]["counts"]["scenes"] = 1


def _no_scene_count(card: Capsule) -> None:
    card["experiment"]["split"]["scene_count"] = None


def _no_dataset(card: Capsule) -> None:
    card["experiment"]["dataset"]["id"] = None


def _no_checkpoint_hash(card: Capsule) -> None:
    card["experiment"]["checkpoint"]["sha256"] = None
    card["checkpoint"]["sha256"] = None


def _fault(card: Capsule) -> None:
    card["experiment"]["fault"] = exported_fixture()["experiment"]["fault"]
    card["perturbation"] = exported_fixture()["perturbation"]


def _noise(card: Capsule) -> None:
    card["run"]["eval_noise"] = "delay 100 ms"


def _unrankable(card: Capsule) -> None:
    for row in card["results"]["summary"]["rows"]:
        row["scores"][0]["map_all"] = None


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (_partial, "run.status is partial"),
        (_one_scene_scored, "results.summary.scenes_evaluated is 1, but the split has 2 scenes"),
        (_one_scene_run, "run.counts.scenes is 1, but the split has 2 scenes"),
        (_no_scene_count, "experiment.split.scene_count or scene_ids_sha256 is unknown"),
        (_no_dataset, "experiment.dataset.id is unknown: put a dataset.json"),
        (_no_checkpoint_hash, "experiment.checkpoint.sha256 is unknown"),
        (_fault, "experiment.fault is set"),
        (_noise, "run.eval_noise is delay 100 ms"),
        (_unrankable, "results.summary has no pooled row"),
    ],
)
def test_an_incomplete_or_unrankable_capsule_is_refused_naming_the_field(
    change: Callable[[Capsule], None], expected: str
) -> None:
    card = submitted()
    change(card)
    problems = capsule_problems(restamp(card))
    assert any(p.startswith(expected) for p in problems), problems


def test_only_a_capsule_that_passes_its_own_card_check_is_considered() -> None:
    card = submitted()
    card["run"]["counts"]["scenes"] = 1
    assert any("the file was changed after it was written" in p for p in capsule_problems(card))
    version_1 = {**submitted(), "schema_version": 1}
    assert capsule_problems(version_1)[0].startswith("schema_version is 1, not 2")
    assert capsule_problems([1]) == ["the file is not a JSON object: put one capsule in each file"]


def _extra_key(card: Capsule) -> None:
    card["notes"] = "added by hand"


def _status_done(card: Capsule) -> None:
    card["run"]["status"] = "done"


def _gpu_path(card: Capsule) -> None:
    card["run"]["hardware"]["gpu"] = "/home/zz9999/x"


def _gpu_host(card: Capsule) -> None:
    card["run"]["hardware"]["gpu"] = "Example GPU on login.example.edu"


CARD_REMEDY = "export the capsule again (coperceive repro export RUN --capsule) and prepare it"
LEAK_REMEDY = "a capsule on the board is public, so remove that value from the run's files"


@pytest.mark.parametrize(
    ("change", "expected", "remedy"),
    [
        (_extra_key, "$.notes: is not part of the repro card; ", CARD_REMEDY),
        (_status_done, "$.run.status: value is not one of the allowed names; ", CARD_REMEDY),
        (_gpu_path, "$.run.hardware.gpu contains a filesystem path: ", LEAK_REMEDY),
        (_gpu_host, "$.run.hardware.gpu contains a hostname or an account name: ", LEAK_REMEDY),
    ],
)
def test_a_capsule_its_schema_or_the_leak_scan_refuses_is_refused_naming_the_field_and_remedy(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    change: Callable[[Capsule], None],
    expected: str,
    remedy: str,
) -> None:
    card = submitted()
    change(card)
    restamp(card)
    problems = capsule_problems(card)
    named = [p for p in problems if p.startswith(expected)]
    assert len(named) == 1, problems
    assert remedy in named[0]
    assert all(CARD_REMEDY in p for p in problems), problems
    path = tmp_path / "capsule.json"
    path.write_text(card_text(card), encoding="utf-8")
    with pytest.raises(SystemExit) as stopped:
        main(["repro", "leaderboard", "check", str(path)])
    assert stopped.value.code == 1
    assert f"{path}: {named[0]}\n" in capsys.readouterr().err
    with pytest.raises(ReproError, match="The leaderboard capsule was not written"):
        prepare(card)


def test_a_row_of_the_board_names_the_coperceive_commit_of_the_run(tmp_path: Path) -> None:
    """The code that made the run, not the coperceive that exported the capsule."""
    known, older = submitted(key="fusion-a", ap=0.71), submitted(key="fusion-b", ap=0.61)
    known["run"]["code"].update(coperceive_commit="c3" * 20, coperceive_changed=True)
    older["run"]["code"]["coperceive_commit"] = None
    for card in (known, older):
        write(tmp_path, restamp(card))
    entries, problems = check_folder(tmp_path)
    assert problems == []
    first, second = tables_of(build_board(entries))[0]["rows"]
    assert (first["coperceive_commit"], first["coperceive_changed"]) == ("c3" * 20, True)
    assert (second["coperceive_commit"], second["coperceive_changed"]) == (None, None)


def test_the_board_has_one_table_per_preset_and_never_ranks_two_presets_together(
    tmp_path: Path,
) -> None:
    for card in (
        submitted(key="fusion-a", ap=0.61),
        submitted(key="fusion-b", ap=0.71),
        submitted(OPENCOOD, key="fusion-c", ap=0.95),
    ):
        write(tmp_path, card)
    entries, problems = check_folder(tmp_path)
    assert problems == []
    board = build_board(entries)
    tables = tables_of(board)
    assert [table["preset"]["id"] for table in tables] == [DEFAULT, OPENCOOD]
    default, opencood = tables
    assert [row["model"] for row in default["rows"]] == ["fusion-b", "fusion-a"]
    assert [row["rank"] for row in default["rows"]] == [1, 2]
    assert default["rows"][0]["map"] == [0.71, 0.61]
    assert default["preset"]["thresholds"] == [0.5, 0.7]
    assert [row["model"] for row in opencood["rows"]] == ["fusion-c"]
    assert opencood["rows"][0]["ranked_by"] == 0.85  # the display threshold 0.5, second of three
    assert default["split"] == {
        "name": "test",
        "scene_count": 2,
        "scene_ids_sha256": submitted()["experiment"]["split"]["scene_ids_sha256"],
    }
    assert board_text(build_board(entries)) == board_text(board)


def test_results_on_other_scenes_or_datasets_are_other_tables_and_equal_scores_share_a_rank(
    tmp_path: Path,
) -> None:
    other_dataset = exported(key="fusion-d")
    other_dataset["experiment"]["dataset"]["id"] = "synthetic-city"
    other_scenes = exported(key="fusion-e")
    names = ["scene_c", "scene_d"]
    other_scenes["split"]["scene_ids"] = names
    other_scenes["experiment"]["split"]["scene_ids"] = list(names)
    other_scenes["experiment"]["split"]["scene_ids_sha256"] = scene_ids_sha256(names)
    for card in (
        submitted(key="fusion-a", ap=0.7),
        submitted(key="fusion-b", ap=0.7),
        submitted(key="fusion-c", ap=0.5),
        prepare(restamp(other_dataset)),
        prepare(restamp(other_scenes)),
    ):
        write(tmp_path, card)
    entries, problems = check_folder(tmp_path)
    assert problems == []
    tables = tables_of(build_board(entries))
    assert len(tables) == 3
    ranks = {row["model"]: row["rank"] for table in tables for row in table["rows"]}
    assert ranks == {"fusion-a": 1, "fusion-b": 1, "fusion-c": 3, "fusion-d": 1, "fusion-e": 1}


def test_a_folder_refuses_a_misnamed_file_a_duplicate_experiment_and_a_bad_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = submitted()
    again = json.loads(json.dumps(first))
    again["run"]["run_id"] = "fusion-a-test-02"
    write(tmp_path, first)
    write(tmp_path, restamp(again))
    write(tmp_path, submitted(key="fusion-b"), name="results.json")
    # A misnamed copy that sorts first is refused for its name and does not make the
    # correctly named file a duplicate; a link to a capsule is refused as not a file.
    write(tmp_path, first, name="a-copy.json")
    (tmp_path / "capsules" / "linked.json").symlink_to(tmp_path / "capsules" / "a-copy.json")
    (tmp_path / "capsules" / "broken.json").write_text("{", encoding="utf-8")
    (tmp_path / "capsules" / "README.md").write_text("not read", encoding="utf-8")
    (tmp_path / "capsules" / ".json").write_text("hidden: not read", encoding="utf-8")
    (tmp_path / "capsules" / "notes.txt").write_text("not a capsule", encoding="utf-8")
    (tmp_path / "capsules" / "older").mkdir()
    entries, problems = check_folder(tmp_path)
    kept, refused = sorted([f"{first['id']}.json", f"{again['id']}.json"])
    assert [entry.file for entry in entries] == [kept]
    named = submitted(key="fusion-b")["id"]
    misnamed = f"capsules/results.json: the file is named results.json; name it {named}.json"
    assert misnamed in problems
    copy = f"capsules/a-copy.json: the file is named a-copy.json; name it {first['id']}.json"
    assert copy in problems
    assert any(p.startswith("capsules/linked.json: is not a file.") for p in problems)
    duplicate = [p for p in problems if "is already listed by" in p]
    assert len(duplicate) == 1 and duplicate[0].startswith(f"capsules/{refused}: ")
    assert duplicate[0].endswith(
        f"already listed by capsules/{kept}: an experiment is on the board once. Remove one "
        "of the two files."
    )
    unreadable = "capsules/broken.json: the file cannot be read as JSON"
    assert any(p.startswith(unreadable) for p in problems)
    not_json = "capsules/notes.txt: the file cannot be read as JSON"
    assert any(p.startswith(not_json) for p in problems)
    assert (
        "capsules/older: is not a file. The capsules folder holds only README.md and capsule "
        "files: move it out of the folder"
    ) in problems
    assert not any(p.startswith(("capsules/README.md", "capsules/.json")) for p in problems)
    monkeypatch.setattr(leaderboard, "CAPSULE_LIMIT", 10)
    _, problems = check_folder(tmp_path)
    assert any("more than the 10 a leaderboard capsule may have" in p for p in problems)


def test_a_board_that_is_not_the_one_the_capsules_give_is_refused(tmp_path: Path) -> None:
    write(tmp_path, submitted())
    entries, _ = check_folder(tmp_path)
    (tmp_path / BOARD_FILE).write_text(board_text(build_board([])), encoding="utf-8")
    assert board_problems(tmp_path, entries) == [
        f"{BOARD_FILE} is not the board the capsules give: run coperceive repro leaderboard "
        f"build {tmp_path} and commit {BOARD_FILE} with the capsules"
    ]
    (tmp_path / BOARD_FILE).write_text(board_text(build_board(entries)), encoding="utf-8")
    assert board_problems(tmp_path, entries) == []


def test_the_committed_board_is_current_and_every_committed_capsule_may_be_listed() -> None:
    folder = ROOT / "site" / "leaderboard"
    entries, problems = check_folder(folder)
    assert problems == []
    assert board_problems(folder, entries) == []


def label(folder: Path, value: object) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / MAINTAINERS_FILE).write_text(json.dumps(value), encoding="utf-8")


def test_only_the_runs_maintainers_json_lists_are_labelled_as_the_maintainers(
    tmp_path: Path,
) -> None:
    ours, other = submitted(key="fusion-a", ap=0.61), submitted(key="fusion-b", ap=0.71)
    write(tmp_path, ours)
    write(tmp_path, other)
    entries, problems = check_folder(tmp_path)
    assert problems == []
    unlabelled = build_board(entries)
    rows = tables_of(unlabelled)[0]["rows"]
    assert [row["maintainers_run"] for row in rows] == [False, False]
    label(tmp_path, {"maintainers_runs": [ours["id"]]})
    entries, problems = check_folder(tmp_path)
    assert problems == []
    board = build_board(entries)
    rows = tables_of(board)[0]["rows"]
    # The label changes no order: the submitted result with the higher score stays first.
    assert [(row["model"], row["rank"], row["maintainers_run"]) for row in rows] == [
        ("fusion-b", 1, False),
        ("fusion-a", 2, True),
    ]
    # A board written before the list changed is not current.
    (tmp_path / BOARD_FILE).write_text(board_text(unlabelled), encoding="utf-8")
    assert len(board_problems(tmp_path, entries)) == 1
    (tmp_path / BOARD_FILE).write_text(board_text(board), encoding="utf-8")
    assert board_problems(tmp_path, entries) == []


def test_a_capsule_cannot_claim_the_maintainers_label_itself() -> None:
    card = submitted()
    card["maintainers_run"] = True
    problems = capsule_problems(restamp(card))
    assert any(p.startswith("$.maintainers_run: is not part of the repro card") for p in problems)


SHAPE = '{"maintainers_runs": ["card-...", ...]}'


@pytest.mark.parametrize(
    "value",
    [
        [],
        {},
        {"maintainers_runs": "card-000000000000"},
        {"maintainers_runs": [1]},
        {"maintainers_runs": [], "note": "x"},
    ],
)
def test_a_list_of_maintainers_runs_of_another_shape_is_refused(
    tmp_path: Path, value: object
) -> None:
    label(tmp_path, value)
    _, problems = check_folder(tmp_path)
    assert len(problems) == 1
    assert problems[0].startswith(f"{MAINTAINERS_FILE}: is not a list of card ids; write it as ")
    assert SHAPE in problems[0]


def test_a_listed_run_without_its_capsule_or_listed_twice_stops_check_and_build(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    card = submitted()
    write(tmp_path, card)
    label(tmp_path, {"maintainers_runs": [card["id"], card["id"], "card-000000000000"]})
    for command in ("check", "build"):
        with pytest.raises(SystemExit) as stopped:
            main(["repro", "leaderboard", command, str(tmp_path)])
        assert stopped.value.code == 1
        said = capsys.readouterr().err
        assert f"{MAINTAINERS_FILE}: {card['id']} is listed more than once; keep one\n" in said
        assert (
            f"{MAINTAINERS_FILE}: card-000000000000 has no file capsules/card-000000000000.json; "
            "remove the id, or add its capsule\n"
        ) in said
    assert not (tmp_path / BOARD_FILE).exists()
    (tmp_path / MAINTAINERS_FILE).write_text("{", encoding="utf-8")
    _, problems = check_folder(tmp_path)
    assert len(problems) == 1
    assert problems[0].startswith(f"{MAINTAINERS_FILE}: the file cannot be read as JSON (")


def test_the_command_prepares_checks_and_builds(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "capsule.json"
    source.write_text(card_text(exported()), encoding="utf-8")
    folder = tmp_path / "board"
    (folder / "capsules").mkdir(parents=True)
    with pytest.raises(SystemExit):
        main(["repro", "leaderboard", "check", str(source)])
    assert f"{source}: job holds a value" in capsys.readouterr().err
    main(["repro", "leaderboard", "prepare", str(source), "--out", str(folder / "capsules")])
    written = folder / "capsules" / f"{submitted()['id']}.json"
    assert capsys.readouterr().out == f"wrote {written}\n"
    assert written.read_text(encoding="utf-8") == card_text(submitted())
    main(["repro", "leaderboard", "check", str(written)])
    assert capsys.readouterr().out == f"checked {written}: it may be listed\n"
    with pytest.raises(SystemExit):
        main(["repro", "leaderboard", "check", str(folder)])
    assert "board.json is not the board the capsules give" in capsys.readouterr().err
    main(["repro", "leaderboard", "build", str(folder)])
    assert capsys.readouterr().out == f"wrote {folder / BOARD_FILE} (1 capsule in 1 table)\n"
    main(["repro", "leaderboard", "check", str(folder)])
    assert capsys.readouterr().out == f"checked 1 capsule in {folder}; board.json is current\n"
    edited = json.loads(written.read_text(encoding="utf-8"))
    edited["results"]["summary"]["rows"][-1]["scores"][0]["map_all"] = 0.99
    written.write_text(card_text(edited), encoding="utf-8")
    for command in ("check", "build"):
        with pytest.raises(SystemExit):
            main(["repro", "leaderboard", command, str(folder)])
        assert f"capsules/{written.name}: " in capsys.readouterr().err


def test_prepare_into_a_folder_that_does_not_exist_yet_makes_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "capsule.json"
    source.write_text(card_text(exported()), encoding="utf-8")
    folder = tmp_path / "board" / "capsules"
    main(["repro", "leaderboard", "prepare", str(source), "--out", str(folder)])
    written = folder / f"{submitted()['id']}.json"
    assert capsys.readouterr().out == f"wrote {written}\n"
    assert [path.name for path in folder.iterdir()] == [written.name]
    main(["repro", "leaderboard", "build", str(tmp_path / "board")])
    assert "(1 capsule in 1 table)" in capsys.readouterr().out
    named = tmp_path / "elsewhere" / "mine.JSON"
    main(["repro", "leaderboard", "prepare", str(source), "--out", str(named)])
    assert named.read_text(encoding="utf-8") == card_text(submitted())


def test_prepare_refuses_what_the_form_cannot_fix_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    card = exported()
    card["run"]["status"] = "failed"
    source = tmp_path / "capsule.json"
    source.write_text(card_text(restamp(card)), encoding="utf-8")
    out = tmp_path / "out.json"
    with pytest.raises(SystemExit):
        main(["repro", "leaderboard", "prepare", str(source), "--out", str(out)])
    refusal = "The leaderboard capsule was not written: run.status is failed"
    assert refusal in capsys.readouterr().err
    assert not out.exists()
