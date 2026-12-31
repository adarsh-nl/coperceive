# SPDX-License-Identifier: Apache-2.0
"""Scene search on synthetic scenes: which scenes and samples a query finds, and the CLI."""

from __future__ import annotations

import json
import random
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from coperceive.cli import main
from coperceive.search import commands as commands_module
from coperceive.search.evaluate import Hit, search
from coperceive.search.index import (
    BuildReport,
    SceneFacts,
    build_index,
    dump_index,
    load_index,
)
from coperceive.search.language import QueryError

from tests.conftest import sample_scene
from tests.test_scene_index import town_scene, write_fixture_scene, write_library
from tests.test_scene_query_language import VALID

COOP = ("coop-fixture", "coop")
PAIR = ("synthetic", "nested/pair")
TOWN = ("town-night", "town")


def _scene(key: tuple[str, str]) -> Hit:
    """A hit of a query without a per-sample test: the scene opens at its first sample."""
    return Hit(*key, 0, 0)


def _samples(key: tuple[str, str], first_index: int, *times_us: int) -> Hit:
    return Hit(*key, times_us[0], first_index, len(times_us), times_us)


# query, hits in result order, fields without a value and in how many scenes
CASES: list[tuple[str, list[Hit], dict[str, int]]] = [
    ("agents >= 3", [_scene(COOP)], {}),
    ("agents = 2", [_scene(PAIR), _scene(TOWN)], {}),
    ("agents[uav] >= 1 and classes has pedestrian", [_scene(COOP), _scene(PAIR)], {}),
    ("agent_types has all (vehicle, infrastructure)", [_scene(COOP)], {}),
    ("samples > 5 or duration <= 100ms", [_scene(COOP), _scene(TOWN)], {}),
    ("boxes[car] in 2..3", [_scene(PAIR), _scene(TOWN)], {}),
    ("boxes[truck] = 0 and boxes in (3, 9)", [_scene(PAIR), _scene(TOWN)], {}),
    ("classes has any (cone, cyclist)", [_scene(COOP), _scene(TOWN)], {}),
    ("classes has all (car, cyclist)", [_scene(TOWN)], {}),
    ("range.median in 0..1m", [_scene(COOP), _scene(PAIR)], {}),
    ("range.max > 0.04km", [_scene(TOWN)], {}),
    ("agent_distance.max >= 100", [_scene(COOP)], {}),
    ('id contains "fix" or town = Town03', [_scene(COOP), _scene(TOWN)], {"town": 2}),
    ("dataset in (opv2v, griffin) and duration < 0.2s", [_scene(TOWN)], {"dataset": 1}),
    ("dataset != opv2v", [_scene(COOP)], {"dataset": 1}),
    ("weather = rain", [_scene(TOWN)], {"weather": 2}),
    ("not weather = rain", [], {"weather": 2}),
    ("not weather = sunny", [_scene(TOWN)], {"weather": 2}),
    ("weather = rain or agents >= 3", [_scene(COOP), _scene(TOWN)], {"weather": 2}),
    ("weather != rain and agents >= 3", [], {"weather": 2}),
    ('time_of_day = "night"', [_scene(TOWN)], {"time_of_day": 2}),
    ("recorded(weather)", [_scene(TOWN)], {}),
    ("not recorded(seen_by.one)", [_scene(PAIR)], {}),
    ("seen_by.many >= 2", [_scene(COOP)], {"seen_by.many": 1}),
    ("visibility.min < 0.5", [_scene(COOP)], {"visibility.min": 1}),
    (
        "sample.boxes[car] >= 2",
        [_samples(COOP, 2, 100_000), _samples(PAIR, 1, 100_000)],
        {},
    ),
    (
        "sample.range.max > 8 and sample.agents = 2",
        [_samples(COOP, 2, 100_000), _samples(TOWN, 0, 0, 100_000)],
        {"sample.range.max": 2},
    ),
    (
        "sample.seen_by.one = 1 and sample.time >= 0.1s",
        [_samples(COOP, 2, 100_000, 200_000), _samples(TOWN, 1, 100_000)],
        {"sample.seen_by.one": 1},
    ),
    (
        "sample.agent_distance.min < 10m",
        [_samples(COOP, 2, 100_000, 200_000), _samples(PAIR, 0, 0, 100_000, 200_000)],
        {"sample.agent_distance.min": 1},
    ),
    (
        "sample.agents[infrastructure] = 1 and sample.agents = 1",
        [_samples(COOP, 6, 400_000)],
        {},
    ),
    (
        "agents = 2 and sample.index = 0",
        [_samples(PAIR, 0, 0), _samples(TOWN, 0, 0)],
        {},
    ),
    (
        "sample.classes has sign or (sample.visibility.min >= 0.8 and dataset = opv2v)",
        [_samples(COOP, 2, 100_000)],
        {"sample.visibility.min": 3, "dataset": 1},
    ),
    (
        "not sample.boxes > 0 and sample.agent_types has uav and samples = 7",
        [_samples(COOP, 1, 50_000, 160_000)],
        {},
    ),
]


@pytest.fixture(scope="module")
def library(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, tuple[SceneFacts, ...]]:
    root = write_library(tmp_path_factory.mktemp("search") / "scenes")
    return root, load_index(build_index(root).index_path)


@pytest.mark.parametrize(("query", "hits", "no_value"), CASES)
def test_a_query_finds_exactly_its_scenes_and_samples(
    query: str,
    hits: list[Hit],
    no_value: dict[str, int],
    library: tuple[Path, tuple[SceneFacts, ...]],
) -> None:
    result = search(library[1], query)
    assert list(result.hits) == hits
    assert result.no_value == dict(sorted(no_value.items()))
    assert (result.query, result.scenes_searched, result.unknown_classes) == (query, 3, ())


def test_a_class_that_no_scene_has_is_named(library: tuple[Path, tuple[SceneFacts, ...]]) -> None:
    result = search(library[1], "boxes[pedestrain] > 0 or classes has any (car, bus)")
    assert result.unknown_classes == ("bus", "pedestrain")
    assert [hit.scene_id for hit in result.hits] == ["coop-fixture", "synthetic", "town-night"]


def test_the_order_of_hits_does_not_depend_on_the_order_of_scenes(
    library: tuple[Path, tuple[SceneFacts, ...]],
) -> None:
    scenes = list(library[1])
    twin = replace(scenes[2], path="another/town")  # the same scene id under a second path
    expected = search([*scenes, twin], "sample.agents >= 1 or agents >= 1")
    assert [hit.path for hit in expected.hits] == ["coop", "nested/pair", "another/town", "town"]
    rng = random.Random(7)
    for _ in range(10):
        shuffled = [*scenes, twin]
        rng.shuffle(shuffled)
        assert search(shuffled, "sample.agents >= 1 or agents >= 1") == expected


def test_a_scene_without_samples_matches_scene_tests_only(
    library: tuple[Path, tuple[SceneFacts, ...]],
) -> None:
    empty = replace(library[1][2], path="empty", samples=())
    assert search([empty], "agents = 2").hits == (Hit("town-night", "empty", None, None),)
    per_sample = search([empty], "sample.boxes >= 0")
    assert (per_sample.hits, per_sample.no_value) == ((), {"sample.boxes": 1})


def test_a_duration_with_a_unit_is_exact_at_a_sample_time(tmp_path: Path) -> None:
    """700 ms has to be the very number of the sample at 700000 us (700000 / 1e6), and
    1400 ms the duration of a scene that ends at 1400000 us; 700 * 0.001 is neither."""
    root = tmp_path / "scenes"
    write_fixture_scene(town_scene(times_us=(0, 700_000, 1_400_000)), root / "slow", "opv2v")
    scenes = load_index(build_index(root).index_path)
    slow = ("town-night", "slow")
    cases: dict[str, list[Hit]] = {
        "sample.time = 700ms": [_samples(slow, 1, 700_000)],
        "sample.time = 0.7s": [_samples(slow, 1, 700_000)],
        "sample.time >= 700ms": [_samples(slow, 1, 700_000, 1_400_000)],
        "sample.time > 700ms": [_samples(slow, 2, 1_400_000)],
        "sample.time < 700ms": [_samples(slow, 0, 0)],
        "sample.time <= 700ms": [_samples(slow, 0, 0, 700_000)],
        "sample.time != 700ms": [_samples(slow, 0, 0, 1_400_000)],
        "sample.time in 700ms..1400ms": [_samples(slow, 1, 700_000, 1_400_000)],
        "sample.time in (700ms, 1.4s)": [_samples(slow, 1, 700_000, 1_400_000)],
        "duration = 1400ms": [_scene(slow)],
        "duration >= 1400ms and duration <= 1.4s": [_scene(slow)],
        "duration < 1400ms or duration > 1400ms": [],
    }
    for query, hits in cases.items():
        assert list(search(scenes, query).hits) == hits, query


def test_every_valid_query_can_be_evaluated(library: tuple[Path, tuple[SceneFacts, ...]]) -> None:
    for query, _tree in VALID:
        assert search(library[1], query) == search(library[1], query)
    assert search([], "agents >= 1").hits == ()
    with pytest.raises(QueryError):
        search(library[1], "agents >=")


def test_the_cli_builds_the_index_and_reports_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = write_library(tmp_path / "scenes")
    index = root / ".coperceive-index" / "scenes.json"
    main(["scenes", "index", str(root)])
    size = index.stat().st_size
    assert capsys.readouterr().out.splitlines() == [
        "indexed 3 reused 0 removed 0 failed 0",
        f"wrote {index} ({size} bytes)",
    ]
    main(["scenes", "index", str(root)])
    assert capsys.readouterr().out.splitlines() == [
        "indexed 0 reused 3 removed 0 failed 0",
        f"unchanged {index} ({size} bytes)",
    ]
    other = tmp_path / "other.json"
    main(["scenes", "index", str(root), "--index", str(other), "--rebuild", "--json"])
    assert json.loads(capsys.readouterr().out) == {
        "index_path": str(other),
        "indexed": ["coop", "nested/pair", "town"],
        "reused": [],
        "removed": [],
        "failed": [],
        "written": True,
        "size_bytes": size,
    }
    assert other.read_bytes() == index.read_bytes()


def test_the_cli_prints_hits_as_text_and_as_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = write_library(tmp_path / "scenes")
    main(["scenes", "index", str(root)])
    capsys.readouterr()
    query = "weather = rain or sample.boxes[pedestrain] >= 1 or sample.boxes[car] >= 2"
    main(["scenes", "search", str(root), query])
    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out.splitlines() == [
        f"query: {query}",
        "scenes searched: 3, matching: 3",
        "coop-fixture\tcoop\ttime_us=100000\tsample=2\tmatched=1",
        "synthetic\tnested/pair\ttime_us=100000\tsample=1\tmatched=1",
        "town-night\ttown\ttime_us=0\tsample=0\tmatched=2",
        "no value: weather in 2 of 3 scenes (not recorded, or nothing to measure)",
        "no weather stored: griffin in 1 of 3 scenes (probably prepared by an earlier version; "
        "prepare them again from the same raw files, then update the index)",
        'unknown class: "pedestrain" is in no indexed scene',
    ]
    main(["scenes", "search", str(root), "agents >= 3", "--json"])
    assert json.loads(capsys.readouterr().out) == {
        "format": "coperceive-scene-search",
        "format_version": 1,
        "query": "agents >= 3",
        "scenes_searched": 3,
        "hits": [
            {
                "scene_id": "coop-fixture",
                "path": "coop",
                "time_us": 0,
                "sample_index": 0,
                "samples_matched": None,
                "times_us": None,
            }
        ],
        "no_value": {},
        "unknown_classes": [],
        "index_check": {"changed": [], "new": [], "removed": []},
    }
    main(["scenes", "search", str(root), "sample.boxes[car] >= 3", "--json", "--no-check"])
    document = json.loads(capsys.readouterr().out)
    assert document["index_check"] is None
    assert document["hits"] == [
        {
            "scene_id": "coop-fixture",
            "path": "coop",
            "time_us": 100_000,
            "sample_index": 2,
            "samples_matched": 1,
            "times_us": [100_000],
        }
    ]
    main(["scenes", "search", str(root), "agents >= 3"])
    assert capsys.readouterr().out.splitlines()[2] == (
        "coop-fixture\tcoop\ttime_us=0\tsample=0\tmatched=scene"
    )


def test_the_cli_says_when_the_index_is_out_of_date(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = write_library(tmp_path / "scenes")
    main(["scenes", "index", str(root)])
    write_fixture_scene(town_scene(extra_box=True), root / "town", "opv2v")
    write_fixture_scene(sample_scene(), root / "added", None)
    capsys.readouterr()
    main(["scenes", "search", str(root), "boxes[car] >= 3"])
    captured = capsys.readouterr()
    assert captured.err.startswith(
        "The scene index is out of date (changed: 1, new or unreadable: 1, removed: 0). "
        "Run `coperceive scenes index` on this folder to update it; "
    )
    assert captured.out.splitlines()[1] == "scenes searched: 3, matching: 1"
    main(["scenes", "search", str(root), "boxes[car] >= 3", "--no-check"])
    assert capsys.readouterr().err == ""
    main(["scenes", "index", str(root)])
    capsys.readouterr()
    main(["scenes", "search", str(root), "boxes[car] >= 3"])
    captured = capsys.readouterr()
    assert (captured.err, captured.out.splitlines()[1]) == ("", "scenes searched: 4, matching: 2")


def test_the_cli_explains_a_wrong_query_a_missing_index_and_a_broken_scene(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = write_library(tmp_path / "scenes")
    with pytest.raises(SystemExit) as wrong_query:
        main(["scenes", "search", str(root), "agents >= 3 and agent = 2"])
    assert wrong_query.value.code == 2
    lines = capsys.readouterr().err.splitlines()
    assert lines[0].startswith('Query error at column 17: Unknown field "agent". Fields: id, ')
    assert lines[1:] == ["  agents >= 3 and agent = 2", " " * 18 + "^"]

    with pytest.raises(SystemExit) as no_index:
        main(["scenes", "search", str(root), "agents >= 3"])
    assert no_index.value.code == 2
    index = root / ".coperceive-index" / "scenes.json"
    assert capsys.readouterr().err == (
        f"There is no scene index at {index}. Build it with `coperceive scenes index ROOT`.\n"
    )

    with pytest.raises(SystemExit) as inside:
        main(["scenes", "index", str(root), "--index", str(root / "town" / "index.json")])
    assert inside.value.code == 2
    assert "would be inside the scene folder" in capsys.readouterr().err

    (root / "town" / "poses.parquet").write_bytes(b"not a parquet file")
    with pytest.raises(SystemExit) as broken:
        main(["scenes", "index", str(root)])
    assert broken.value.code == 1
    captured = capsys.readouterr()
    assert captured.out.splitlines()[0] == "indexed 2 reused 0 removed 0 failed 1"
    assert captured.err.startswith("Could not index town: ")
    assert captured.err.endswith(
        "Check that the scene folder is complete, then run this command again.\n"
    )


def test_a_scene_that_cannot_be_indexed_is_counted_as_new_or_unreadable(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = write_library(tmp_path / "scenes")
    write_fixture_scene(sample_scene(), root / "broken", None)
    (root / "broken" / "poses.parquet").write_bytes(b"not a parquet file")
    with pytest.raises(SystemExit):
        main(["scenes", "index", str(root)])
    capsys.readouterr()
    main(["scenes", "search", str(root), "agents >= 3"])
    captured = capsys.readouterr()
    assert captured.err == (
        "The scene index is out of date (changed: 0, new or unreadable: 1, removed: 0). "
        "Run `coperceive scenes index` on this folder to update it; a scene that command "
        "cannot read stays counted here until its folder is repaired or removed. These "
        "results come from the index as it is.\n"
    )
    assert captured.out.splitlines()[1] == "scenes searched: 3, matching: 1"
    main(["scenes", "search", str(root), "agents >= 3", "--json"])
    document = json.loads(capsys.readouterr().out)
    assert document["index_check"] == {"changed": [], "new": ["broken"], "removed": []}


def test_a_wrong_query_sends_no_control_characters_to_the_terminal(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = write_library(tmp_path / "scenes")
    build_index(root)
    with pytest.raises(SystemExit) as stopped:
        main(["scenes", "search", str(root), 'boxes["\x1b]0;x\x07"] > x'])
    assert stopped.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == "" and "Query error at column" in captured.err
    assert all(ch.isprintable() or ch == "\n" for ch in captured.err)


def test_text_output_sends_no_control_characters_to_the_terminal(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root = write_library(tmp_path / "scenes")
    index = build_index(root).index_path
    # A colour sequence, a window title sequence, and a lone surrogate (an argument that
    # was not valid UTF-8), each inside quotes, where the language allows any character.
    query = 'classes has "\x1b[31mcar\x07" or boxes["\x1b]0;x\x07"] > 0 or weather = "\udc80"'
    main(["scenes", "search", str(root), query])
    captured = capsys.readouterr()
    assert captured.out.splitlines() == [
        'query: classes has " [31mcar " or boxes[" ]0;x "] > 0 or weather = " "',
        "scenes searched: 3, matching: 0",
        "no value: weather in 2 of 3 scenes (not recorded, or nothing to measure)",
        "no weather stored: griffin in 1 of 3 scenes (probably prepared by an earlier version; "
        "prepare them again from the same raw files, then update the index)",
        'unknown class: " [31mcar " is in no indexed scene',
        'unknown class: " ]0;x " is in no indexed scene',
    ]
    assert all(ch.isprintable() or ch == "\n" for ch in captured.out + captured.err)
    main(["scenes", "search", str(root), query, "--json"])
    printed = capsys.readouterr().out
    assert printed.isascii() and json.loads(printed)["query"] == query

    # Names that come from disk: a scene id and a path with control characters.
    named = replace(load_index(index)[0], scene_id="id\x1b[2J", path="co\rop")
    other = tmp_path / "other.json"
    other.write_text(dump_index([named]), encoding="utf-8")
    main(["scenes", "search", str(root), "agents >= 3", "--index", str(other), "--no-check"])
    assert capsys.readouterr().out.splitlines()[2] == (
        "id [2J\tco op\ttime_us=0\tsample=0\tmatched=scene"
    )

    # A folder name and an error text in the index report. Not every platform lets a test
    # create such a folder, so the report is handed to the command directly.
    def report(*_args: object, **_options: object) -> BuildReport:
        failed = (("bad\x1bname", "ValueError: no\x07"),)
        return BuildReport(Path("i\x1b.json"), (), (), (), failed, False, 0)

    monkeypatch.setattr(commands_module, "build_index", report)
    with pytest.raises(SystemExit) as stopped:
        main(["scenes", "index", str(root)])
    assert stopped.value.code == 1
    captured = capsys.readouterr()
    assert captured.out.splitlines() == [
        "indexed 0 reused 0 removed 0 failed 1",
        "unchanged i .json (0 bytes)",
    ]
    assert captured.err == (
        "Could not index bad name: ValueError: no . Check that the scene folder is "
        "complete, then run this command again.\n"
    )


def test_the_cli_says_what_to_do_when_the_index_file_cannot_be_written(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = write_library(tmp_path / "scenes")
    a_file = tmp_path / "notes.txt"
    a_file.write_text("not a folder\n", encoding="utf-8")
    for target, reason in ((tmp_path, "it is a folder, not a file"), (a_file / "i.json", "")):
        with pytest.raises(SystemExit) as stopped:
            main(["scenes", "index", str(root), "--index", str(target)])
        assert stopped.value.code == 2
        captured = capsys.readouterr()
        assert captured.out == ""
        assert captured.err.startswith(f"The index file {target} cannot be written ({reason}")
        assert captured.err.endswith(
            "). Pass --index PATH with a file in a folder you can write to.\n"
        )


def test_a_search_loads_no_numpy_or_pyarrow(tmp_path: Path) -> None:
    """The app's search runs this command on a login node: it must start fast."""
    root = write_library(tmp_path / "scenes")
    build_index(root)
    argv = ["scenes", "search", str(root), "sample.boxes[car] >= 2", "--json"]
    probe = (
        "import json, sys\n"
        "from coperceive.cli import main\n"
        f"main({argv!r})\n"
        "print(json.dumps(sorted({name.split('.')[0] for name in sys.modules})))\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", probe], check=True, capture_output=True, text=True, timeout=120
    ).stdout
    loaded = set(json.loads(out.strip().splitlines()[-1]))
    assert "coperceive" in loaded
    assert not loaded & {"numpy", "pyarrow", "PIL", "yaml"}
