# SPDX-License-Identifier: Apache-2.0
"""Scene search for the app: the server's routes, ``coperceive scenes app`` and their answer."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, cast

import pytest
from coperceive.app.server import create_app
from coperceive.cli import main
from coperceive.search import index as index_module
from coperceive.search import service
from coperceive.search.index import (
    INDEX_DIR,
    INDEX_FILE,
    IndexNotWritable,
    build_index,
    check_index,
    load_index,
)
from coperceive.search.language import MAX_DEPTH, MAX_QUERY_CHARS, parse
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.conftest import sample_scene
from tests.test_scene_index import town_scene, write_fixture_scene, write_library

_HEADERS = {"Authorization": "Bearer secret", "X-Coperceive-Request": "1"}
STATE = "/api/scene-search/index"
SEARCH = "/api/scene-search"
# Scene tests, per-sample tests, a fact most scenes do not record and a class nobody has.
QUERIES = (
    "agents >= 3",
    "sample.boxes[car] >= 2",
    "weather = rain or sample.boxes[pedestrain] >= 1 or sample.boxes[car] >= 2",
    'not dataset = griffin and id contains "n"',
    "sample.time >= 100ms and sample.agent_distance.max > 10m",
)


def _serve(app: FastAPI) -> Any:
    # Any on purpose: the tests read only status codes and JSON bodies.
    return TestClient(app)


def _client(root: Path) -> Any:
    return _serve(create_app(root=root, token="secret"))


def _index(root: Path) -> Path:
    return root / INDEX_DIR / INDEX_FILE


def _built(root: Path) -> Any:
    """A client on ``root`` whose index was built through the route, step by step."""
    client = _client(root)
    for _step in range(20):
        answer = client.post(STATE, headers=_HEADERS).json()
        assert answer["index"]["detail"] is None, answer
        if not answer["build"]["more"]:
            return client
    raise AssertionError("the build did not finish")


def _command_json(capsys: pytest.CaptureFixture[str], *argv: str) -> Any:
    capsys.readouterr()
    main(list(argv))
    return json.loads(capsys.readouterr().out)


def test_the_route_answers_what_the_command_prints(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = write_library(tmp_path / "scenes")
    client = _built(root)
    matching = 0
    for query in QUERIES:
        answer = client.post(SEARCH, headers=_HEADERS, json={"query": query}).json()
        printed = _command_json(capsys, "scenes", "search", str(root), query, "--json")
        assert answer["result"] == printed, query
        assert answer["error"] is None and answer["build"] is None
        assert answer["index"] == {
            "state": "current",
            "scenes_found": 3,
            "scenes_indexed": 3,
            "changed": 0,
            "new": 0,
            "removed": 0,
            "detail": None,
        }
        # The notes are the lines the command prints after its hits, word for word.
        main(["scenes", "search", str(root), query])
        text = capsys.readouterr().out.splitlines()
        assert text[2 + len(printed["hits"]) :] == answer["notes"], query
        matching += len(printed["hits"])
    assert matching >= len(QUERIES), "every query of this test finds something"
    third = client.post(SEARCH, headers=_HEADERS, json={"query": QUERIES[2]}).json()
    assert third["notes"] == [
        "no value: weather in 2 of 3 scenes (not recorded, or nothing to measure)",
        "no weather stored: griffin in 1 of 3 scenes (probably prepared by an earlier version; "
        "prepare them again from the same raw files, then update the index)",
        'unknown class: "pedestrain" is in no indexed scene',
    ]
    first_hit = third["result"]["hits"][0]
    assert first_hit == {
        "scene_id": "coop-fixture",
        "path": "coop",
        "time_us": 100_000,
        "sample_index": 2,
        "samples_matched": 1,
        "times_us": [100_000],
    }


def test_the_route_and_the_command_load_and_search_through_the_same_functions(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The index is loaded and checked in one place and searched in one place, whoever asks."""
    root = write_library(tmp_path / "scenes")
    build_index(root)
    calls: list[str] = []
    load_checked, search_loaded = service.load_checked, service.search_loaded

    def loading(*args: Any, **options: Any) -> Any:
        calls.append("load")
        return load_checked(*args, **options)

    def searching(*args: Any) -> Any:
        calls.append("search")
        return search_loaded(*args)

    monkeypatch.setattr(service, "load_checked", loading)
    monkeypatch.setattr(service, "search_loaded", searching)
    printed = _command_json(capsys, "scenes", "search", str(root), QUERIES[0], "--json")
    assert calls == ["load", "search"]
    calls.clear()
    answer = _client(root).post(SEARCH, headers=_HEADERS, json={"query": QUERIES[0]}).json()
    assert calls == ["load", "search"]
    assert answer["result"] == printed and printed["hits"]
    # A wrong query is refused before the search by both; the app still reports the index.
    calls.clear()
    wrong = service.answer(root, "search", "agents >= 3 and agent = 2")
    assert calls == ["load"] and wrong["error"] is not None and wrong["result"] is None
    calls.clear()
    with pytest.raises(SystemExit):
        main(["scenes", "search", str(root), "agents >= 3 and agent = 2"])
    assert calls == []


def test_the_app_command_prints_the_answer_of_the_route(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = write_library(tmp_path / "scenes")
    client = _client(root)
    assert _command_json(capsys, "scenes", "app", str(root), "state") == (
        client.get(STATE, headers=_HEADERS).json()
    )
    built = _command_json(capsys, "scenes", "app", str(root), "build")
    assert built["build"] == {"indexed": 3, "reused": 0, "removed": 0, "failed": [], "more": False}
    assert built["index"]["state"] == "current"
    for query in (*QUERIES, "agents >= 3 and agent = 2", ""):
        printed = _command_json(capsys, "scenes", "app", str(root), "search", f"--query={query}")
        assert printed == client.post(SEARCH, headers=_HEADERS, json={"query": query}).json()


def test_the_app_command_takes_any_query_text_as_one_value(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = write_library(tmp_path / "scenes")
    build_index(root)
    # A leading "-", spaces, quotes, "$", backticks and letters outside ASCII.
    leading = _command_json(capsys, "scenes", "app", str(root), "search", "--query=-agents >= 3")
    assert leading["error"]["code"] == "character" and leading["error"]["position"] == 0
    assert leading["error"]["pointer"] == "  -agents >= 3\n  ^"
    odd = 'id contains "a b $HOME `id` \\" é 日本" or agents >= 3'
    capsys.readouterr()
    main(["scenes", "app", str(root), "search", f"--query={odd}"])
    out = capsys.readouterr().out
    assert out.isascii() and len(out.splitlines()) == 1
    printed = json.loads(out)
    assert printed["result"]["query"] == odd
    assert [hit["path"] for hit in printed["result"]["hits"]] == ["coop"]
    with pytest.raises(SystemExit) as refused:
        main(["scenes", "app", str(root), "rebuild"])
    assert refused.value.code == 2


def test_a_search_never_builds_the_index(tmp_path: Path) -> None:
    root = write_library(tmp_path / "scenes")
    client = _client(root)
    missing = {
        "state": "missing",
        "scenes_found": 3,
        "scenes_indexed": 0,
        "changed": 0,
        "new": 3,
        "removed": 0,
        "detail": None,
    }
    assert client.get(STATE, headers=_HEADERS).json() == {
        "index": missing,
        "build": None,
        "result": None,
        "notes": [],
        "error": None,
    }
    answer = client.post(SEARCH, headers=_HEADERS, json={"query": "agents >= 3"}).json()
    assert answer["index"] == missing and answer["result"] is None and answer["error"] is None
    assert not (root / INDEX_DIR).exists()


def test_the_index_states_and_the_build_route(tmp_path: Path) -> None:
    root = write_library(tmp_path / "scenes")
    client = _client(root)
    built = client.post(STATE, headers=_HEADERS).json()
    assert built["build"] == {"indexed": 3, "reused": 0, "removed": 0, "failed": [], "more": False}
    assert built["index"]["state"] == "current"
    # The file is where the command puts it for this folder, and nowhere inside a scene.
    assert sorted(path.name for path in root.rglob(INDEX_FILE)) == [INDEX_FILE]
    assert _index(root).is_file()

    write_fixture_scene(town_scene(extra_box=True), root / "town", "opv2v")
    write_fixture_scene(sample_scene(), root / "added", None)
    stale = client.post(SEARCH, headers=_HEADERS, json={"query": "boxes[car] >= 3"}).json()
    assert stale["index"] == {
        "state": "out_of_date",
        "scenes_found": 4,
        "scenes_indexed": 3,
        "changed": 1,
        "new": 1,
        "removed": 0,
        "detail": None,
    }
    assert stale["result"]["scenes_searched"] == 3 and len(stale["result"]["hits"]) == 1
    assert stale["result"]["index_check"] == {"changed": ["town"], "new": ["added"], "removed": []}
    again = client.post(STATE, headers=_HEADERS).json()
    assert again["build"] == {"indexed": 2, "reused": 2, "removed": 0, "failed": [], "more": False}
    fresh = client.post(SEARCH, headers=_HEADERS, json={"query": "boxes[car] >= 3"}).json()
    assert fresh["index"]["state"] == "current" and len(fresh["result"]["hits"]) == 2

    _index(root).write_text('{"format": "something else"}\n', encoding="utf-8")
    unreadable = client.post(SEARCH, headers=_HEADERS, json={"query": "agents >= 3"}).json()
    assert unreadable["index"]["state"] == "unreadable" and unreadable["result"] is None
    assert unreadable["index"]["scenes_indexed"] == 0 and unreadable["index"]["new"] == 4
    repaired = client.post(STATE, headers=_HEADERS).json()
    assert repaired["build"]["indexed"] == 4 and repaired["index"]["state"] == "current"


def test_a_build_is_done_in_steps_that_can_be_asked_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = write_library(tmp_path / "scenes")
    build_index(root)
    write_fixture_scene(town_scene(extra_box=True), root / "town", "opv2v")
    write_fixture_scene(sample_scene(), root / "added", None)
    monkeypatch.setattr(service, "BUILD_SECONDS", 0.0)  # no time left after the first scene
    client = _client(root)
    first = client.post(STATE, headers=_HEADERS).json()
    assert first["build"] == {"indexed": 1, "reused": 2, "removed": 0, "failed": [], "more": True}
    assert first["index"]["state"] == "out_of_date"
    assert (first["index"]["changed"], first["index"]["new"]) == (1, 0)
    # The scene that was not read again keeps its earlier entry, so a search still finds it.
    between = client.post(SEARCH, headers=_HEADERS, json={"query": "id = town-night"}).json()
    assert [hit["path"] for hit in between["result"]["hits"]] == ["town"]
    assert between["result"]["index_check"] == {"changed": ["town"], "new": [], "removed": []}
    second = client.post(STATE, headers=_HEADERS).json()
    assert second["build"] == {"indexed": 1, "reused": 3, "removed": 0, "failed": [], "more": False}
    assert second["index"]["state"] == "current" and second["index"]["scenes_indexed"] == 4
    # Step by step gives the bytes of one build of the same folder.
    stepped = _index(root).read_bytes()
    build_index(root, rebuild=True)
    assert _index(root).read_bytes() == stepped


def test_a_build_step_lists_the_folder_twice_and_a_search_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fixed cost of a request on a large library: how often every scene folder is
    listed and compared. A build step does it for the build and for the state it answers."""
    root = write_library(tmp_path / "scenes")
    listed: list[Path] = []
    scene_folders = index_module.scene_folders

    def counting(folder: Path) -> list[tuple[str, Path]]:
        listed.append(folder)
        return scene_folders(folder)

    monkeypatch.setattr(index_module, "scene_folders", counting)
    monkeypatch.setattr(service, "scene_folders", counting)
    built = service.answer(root, "build")
    assert built["build"] is not None and len(listed) == 2
    listed.clear()
    assert service.answer(root, "build")["build"] is not None and len(listed) == 2
    for request in ("state", "search"):
        listed.clear()
        service.answer(root, request, "agents >= 3")
        assert len(listed) == 1, request


def test_a_build_that_cannot_start_says_why_and_writes_nothing(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    for root in (empty, tmp_path / "absent"):
        answer = service.answer(root, "build")
        assert answer["build"] is None, root
        index = cast(dict[str, Any], answer["index"])
        assert index["state"] == "unavailable", root
        assert (index["scenes_found"], index["scenes_indexed"], index["new"]) == (0, 0, 0)
        # The sentence says what is wrong with the folder and what to pass instead.
        wanted = "No scene folders in" if root == empty else "is not a folder"
        assert wanted in str(index["detail"]), root
    assert list(empty.iterdir()) == [] and not (tmp_path / "absent").exists()


def test_a_scene_that_cannot_be_indexed_is_named_and_ends_the_build(tmp_path: Path) -> None:
    root = write_library(tmp_path / "scenes")
    (root / "town" / "poses.parquet").write_bytes(b"not a parquet file")
    answer = _client(root).post(STATE, headers=_HEADERS).json()
    build = answer["build"]
    assert (build["indexed"], build["more"]) == (2, False)
    assert [row["path"] for row in build["failed"]] == ["town"]
    assert build["failed"][0]["reason"]
    assert (answer["index"]["state"], answer["index"]["new"]) == ("out_of_date", 1)


def test_a_wrong_query_is_answered_with_its_position(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = write_library(tmp_path / "scenes")
    client = _client(root)
    query = "agents >= 3 and agent = 2"
    # Before any index problem, as the command does: there is no index here yet.
    answer = client.post(SEARCH, headers=_HEADERS, json={"query": query}).json()
    assert answer["result"] is None and answer["index"]["state"] == "missing"
    with pytest.raises(SystemExit):
        main(["scenes", "search", str(root), query])
    printed = capsys.readouterr().err.splitlines()
    error = answer["error"]
    assert (error["code"], error["position"]) == ("unknown_field", 16)
    assert [error["message"], *error["pointer"].splitlines()] == printed
    assert error["pointer"] == "  agents >= 3 and agent = 2\n" + " " * 18 + "^"


def test_the_parser_limits_hold_on_the_route(tmp_path: Path) -> None:
    root = write_library(tmp_path / "scenes")
    client = _built(root)

    def code(query: str) -> str | None:
        answer = client.post(SEARCH, headers=_HEADERS, json={"query": query}).json()
        assert (answer["error"] is None) != (answer["result"] is None)
        return None if answer["error"] is None else str(answer["error"]["code"])

    longest = "agents >= 3" + " " * (MAX_QUERY_CHARS - len("agents >= 3"))
    assert len(longest) == MAX_QUERY_CHARS and code(longest) is None
    assert code(longest + " ") == "too_long"
    assert code("x" * 200_000) == "too_long"
    assert code("(" * MAX_DEPTH + "agents >= 3" + ")" * MAX_DEPTH) is None
    assert code("(" * (MAX_DEPTH + 1) + "agents >= 3" + ")" * (MAX_DEPTH + 1)) == "depth"
    assert code("not " * (MAX_DEPTH + 1) + "agents >= 3") == "depth"
    assert code("") == "empty"
    assert code("agents >= 3\x00") == "character"


def test_the_examples_under_the_search_box_are_queries(tmp_path: Path) -> None:
    """The app shows two example queries and lets the parser word the length limit."""
    web = Path(__file__).resolve().parents[1] / "web" / "src" / "desktop" / "sceneSearchModel.ts"
    source = web.read_text(encoding="utf-8")
    listed = re.search(r"QUERY_EXAMPLES = \[(.*?)\] as const", source, re.DOTALL)
    assert listed is not None
    examples = re.findall(r'"([^"]+)"', listed.group(1))
    assert len(examples) == 2
    root = write_library(tmp_path / "scenes")
    build_index(root)
    for example in examples:
        parse(example)
        found = service.answer(root, "search", example)
        assert found["error"] is None and found["result"] is not None, example
    room = re.search(r"MAX_QUERY_INPUT = (\d+);", source)
    assert room is not None and int(room.group(1)) > MAX_QUERY_CHARS


def test_the_routes_need_the_token_the_request_header_and_a_query(tmp_path: Path) -> None:
    root = write_library(tmp_path / "scenes")
    client = _client(root)
    token_only = {"Authorization": "Bearer secret"}
    assert client.get(STATE).status_code == 401
    assert client.post(SEARCH, json={"query": "agents >= 3"}).status_code == 401
    assert client.post(STATE, headers=token_only).status_code == 403
    assert client.post(SEARCH, headers=token_only, json={"query": "a"}).status_code == 403
    assert not (root / INDEX_DIR).exists()
    assert client.post(SEARCH, headers=_HEADERS, json={}).status_code == 422
    assert client.post(SEARCH, headers=_HEADERS, json={"query": 3}).status_code == 422


def test_a_folder_that_is_one_scene_gets_no_index(tmp_path: Path) -> None:
    root = tmp_path / "one"
    write_fixture_scene(sample_scene(), root, None)
    before = sorted(path.name for path in root.iterdir())
    client = _client(root)
    for answer in (
        client.get(STATE, headers=_HEADERS).json(),
        client.post(STATE, headers=_HEADERS).json(),
        client.post(SEARCH, headers=_HEADERS, json={"query": "agents >= 1"}).json(),
    ):
        assert answer["index"]["state"] == "unavailable"
        assert answer["index"]["detail"].startswith("This folder is one scene, so it has no scene")
        assert answer["build"] is None and answer["result"] is None
    # Nothing of an index is written into the scene folder.
    assert sorted(path.name for path in root.iterdir()) == before


def test_an_index_that_cannot_be_written_is_said_with_advice_for_the_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = write_library(tmp_path / "scenes")

    def refuse(*_args: object, **_options: object) -> None:
        raise IndexNotWritable("the command's own words, with --index", "Read-only file system")

    monkeypatch.setattr(service, "build_index", refuse)
    answer = _client(root).post(STATE, headers=_HEADERS).json()
    assert answer["build"] is None and answer["index"]["state"] == "unavailable"
    # The counts are the folder's own, read after the step that failed.
    assert (answer["index"]["scenes_found"], answer["index"]["new"]) == (3, 3)
    detail = answer["index"]["detail"]
    assert detail.startswith(
        "The scene index cannot be written to .coperceive-index/scenes.json in this folder "
        "(Read-only file system). Check that you may write to the folder."
    )
    assert "the command's own words" not in detail


def test_one_build_step_at_a_time(tmp_path: Path) -> None:
    root = write_library(tmp_path / "scenes")
    app = create_app(root=root, token="secret")
    client = _serve(app)
    with app.state.scene_index_lock:  # a build step is running
        waiting = client.post(STATE, headers=_HEADERS).json()
        assert waiting["build"] is None and waiting["index"]["state"] == "building"
        assert client.get(STATE, headers=_HEADERS).json()["index"]["state"] == "building"
        assert not (root / INDEX_DIR).exists()
    assert client.post(STATE, headers=_HEADERS).json()["index"]["state"] == "current"


def test_a_cluster_view_and_a_bundle_have_no_scene_search(tmp_path: Path) -> None:
    root = write_library(tmp_path / "scenes")
    for name in ("remote", "bundle_info"):
        app = create_app(root=root, token="secret")
        setattr(app.state, name, {"schema": "stand-in"})
        client = _serve(app)
        for response in (
            client.get(STATE, headers=_HEADERS),
            client.post(STATE, headers=_HEADERS),
            client.post(SEARCH, headers=_HEADERS, json={"query": "agents >= 3"}),
        ):
            assert response.status_code == 400
            assert response.json()["detail"].startswith(
                "Scene search reads a folder of prepared scenes on this computer."
            )
    assert not (root / INDEX_DIR).exists()


def test_a_step_keeps_the_entry_of_a_changed_scene_it_did_not_read(tmp_path: Path) -> None:
    root = write_library(tmp_path / "scenes")
    build_index(root)
    before = {scene.path: scene for scene in load_index(_index(root))}
    write_fixture_scene(town_scene(extra_box=True), root / "town", "opv2v")
    write_fixture_scene(sample_scene(), root / "added", None)
    report = build_index(root, budget_s=0.0)
    assert (report.indexed, report.reused) == (("added",), ("coop", "nested/pair"))
    after = {scene.path: scene for scene in load_index(_index(root))}
    assert after["town"] == before["town"]
    assert check_index(root, tuple(after.values())) == {
        "changed": ["town"],
        "new": [],
        "removed": [],
    }
    # Without a time limit the command reads everything in one call, as before.
    assert build_index(root).indexed == ("town",)


def test_an_app_search_loads_no_numpy_or_pyarrow(tmp_path: Path) -> None:
    """The desktop app starts this command for every search: it must start fast."""
    root = write_library(tmp_path / "scenes")
    build_index(root)
    argv = ["scenes", "app", str(root), "search", "--query=sample.boxes[car] >= 3"]
    probe = (
        "import json, sys\n"
        "from coperceive.cli import main\n"
        f"main({argv!r})\n"
        "print(json.dumps(sorted({name.split('.')[0] for name in sys.modules})))\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", probe], check=True, capture_output=True, text=True, timeout=120
    ).stdout
    answer, loaded = (json.loads(line) for line in out.strip().splitlines()[-2:])
    assert [hit["path"] for hit in answer["result"]["hits"]] == ["coop"]
    assert "coperceive" in loaded
    assert not set(loaded) & {"numpy", "pyarrow", "PIL", "yaml"}
