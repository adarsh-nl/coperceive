# SPDX-License-Identifier: Apache-2.0
"""``POST /api/communication-budget`` gives what ``coperceive eval budget`` gives.

The runs are those of ``tests/budget_fixture.py``; every number is made up. The command is run
as a user runs it, and its files are compared with the route's byte for byte.
"""

from __future__ import annotations

import base64
import io
import json
import shutil
import sys
import zipfile
from pathlib import Path
from typing import Any

import pytest
from coperceive.app.server import create_app
from coperceive.cli import main
from coperceive.remote_view.client import StreamClient
from coperceive.remote_view.scenes import DiskCache, RemoteScenes
from fastapi.testclient import TestClient

from tests.budget_fixture import ODD_RUNS, write_odd_set, write_set

URL = "/api/communication-budget"
HEADERS = {"X-Coperceive-Request": "1"}
RUNS = ["mid-32", "mid-8", "mid-2", "other-8", "late", "early", "alone"]
SAID = {"late": "boxes", "early": "raw_points"}


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("budget-route") / "scenes"
    write_set(root)
    return root


@pytest.fixture
def root(template: Path, tmp_path: Path) -> Path:
    copy = tmp_path / "scenes"
    shutil.copytree(template, copy)
    return copy


def _client(root: Path, **options: Any) -> Any:
    # Any on purpose: the tests read only status codes and JSON bodies.
    options.setdefault("predictions", root / "predictions")
    return TestClient(create_app(root=root, token=options.pop("token", None), **options))


def _body(runs: list[str], said: dict[str, str] | None = None, **more: Any) -> dict[str, Any]:
    kinds = SAID if said is None else said
    return {"runs": [{"run_id": run, "payload": kinds.get(run)} for run in runs], **more}


def _ask(client: Any, body: dict[str, Any]) -> Any:
    answer = client.post(URL, json=body, headers=HEADERS)
    assert answer.status_code == 200, answer.text
    return answer.json()


def _files(answer: Any) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(answer["archive"]))) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def _command(root: Path, out: Path, *flags: str) -> dict[str, bytes]:
    said = [part for run, kind in SAID.items() for part in ("--payload", f"{run}={kind}")]
    main(["eval", "budget", *RUNS, "--root", str(root), *said, "--out", str(out), *flags])
    return {path.name: path.read_bytes() for path in out.iterdir()}


@pytest.mark.parametrize("threshold", [None, 0.7])
def test_the_answer_and_its_files_are_those_of_the_command(
    template: Path, tmp_path: Path, threshold: float | None
) -> None:
    flags = [] if threshold is None else ["--threshold", str(threshold)]
    files = _command(template, tmp_path / "report", *flags)
    assert len(files) == 7
    before = sorted((str(p), p.stat().st_mtime_ns) for p in template.rglob("*"))
    client = _client(template)
    answer = _ask(client, _body(RUNS, threshold=threshold))
    assert _files(answer) == files and answer["files"] == list(_files(answer))
    document = json.loads(files["communication-budget.json"])
    assert answer["document"] == document
    assert answer["caption"] == document["caption"] and document["warnings"] == []
    assert answer["remarks"] == document["notes"] != []
    assert answer["lines"] == document["lines"] == [["mid-2", "mid-8", "mid-32"]]
    assert base64.b64decode(answer["figure_png"]) == files["communication-budget.png"]
    assert answer["no_figure"] is None and answer["left_out"] == []
    # The order in which the runs were chosen changes nothing, the archive's bytes included.
    assert _ask(client, _body(RUNS[::-1], threshold=threshold)) == answer
    assert sorted((str(p), p.stat().st_mtime_ns) for p in template.rglob("*")) == before


def test_the_table_has_the_cells_of_the_command(template: Path, capsys: Any) -> None:
    main(["eval", "budget", "mid-32", "mid-8", "--root", str(template)])
    lines = capsys.readouterr().out.splitlines()
    table = _ask(_client(template), _body(["mid-32", "mid-8"]))["table"]
    for line, cells in zip([lines[0], *lines[2:4]], [table["header"], *table["rows"]], strict=True):
        assert [cell.strip() for cell in line.strip("|").split("|")] == cells
    assert table["rows"][0][:4] == ["1", "mid-8", "features", "8"]


@pytest.mark.parametrize(
    ("body", "words"),
    [
        (_body(["mid-32"]), "takes 2 to 32 runs, not 1"),
        (_body(["mid-32", "mid-32"]), "a run is named twice"),
        (_body(["mid-32", "late"], {}), "does not say what its agents sent; pass --payload"),
        (_body(["mid-32", "late"], {"late": "maps"}), "not 'maps'"),
        (_body(["mid-32", "mid-8"], threshold=0.6), "--threshold 0.6 is not one"),
        (_body(["mid-32", "gone"]), "gone"),
        (_body(["mid-32", "../mid-8"]), "../mid-8"),
    ],
)
def test_a_refusal_has_the_reason_of_the_module(
    template: Path, body: dict[str, Any], words: str
) -> None:
    answer = _client(template).post(URL, json=body, headers=HEADERS)
    assert answer.status_code == 400 and words in answer.json()["detail"], answer.text


def test_a_request_that_must_be_refused_fetches_no_scene(root: Path, tmp_path: Path) -> None:
    """On a cluster dataset the tables of every scored scene are fetched first, which can take
    long. What the request and run.json alone decide is refused before that."""
    fetched: list[str] = []

    class Counting(RemoteScenes):
        def ensure(self, scene_id: str) -> Path | None:
            fetched.append(scene_id)
            return None

    stream = StreamClient([sys.executable, "-c", "raise SystemExit(1)"])  # never started
    mirror = tmp_path / "mirror"
    remote = Counting(stream, mirror, DiskCache(tmp_path / "disk-cache", 1024**2))
    client = _client(mirror, remote=remote, predictions=root / "predictions")
    for body, words in (
        (_body(["mid-32", "late"], {}), "does not say what its agents sent; pass --payload"),
        (_body(["mid-32", "early"], {}), "does not say what its agents sent; pass --payload"),
        (_body(["mid-32", "mid-8"], {"mid-8": "boxes"}), "contradicts the run"),
        (_body(["mid-32", "late"], {"late": "maps"}), "not 'maps'"),
        (_body(["mid-32"]), "takes 2 to 32 runs, not 1"),
        (_body(["mid-32", "mid-32"]), "a run is named twice"),
        (_body(["mid-32", "gone"]), "gone"),
    ):
        answer = client.post(URL, json=body, headers=HEADERS)
        assert answer.status_code == 400 and words in answer.json()["detail"], answer.text
        assert fetched == [], words
    client.post(URL, json=_body(["mid-32", "late"]), headers=HEADERS)
    assert fetched == ["one", "two"]


def test_presets_that_differ_a_fault_and_a_size_that_is_missing_are_all_said(root: Path) -> None:
    write_odd_set(root)
    answer = _ask(_client(root), _body(list(ODD_RUNS), {"odd-unsized": "features"}))
    warnings = answer["document"]["warnings"]
    assert [(item["difference"], item["runs"]) for item in warnings] == [
        ("id", ["odd-fault", "odd-mapped"])
    ]
    assert answer["remarks"][0] == warnings[0]["message"]  # before every note
    assert "differ" in answer["remarks"][0] and len(answer["remarks"]) > 1
    assert "The runs were not all scored under one evaluation preset." in answer["caption"]
    assert "Run with a fault spec: odd-fault." in answer["caption"]
    assert "Without a point: odd-unsized." in answer["caption"]
    header, rows = answer["table"]["header"], answer["table"]["rows"]
    assert [row[1] for row in rows] == ["odd-mapped", "odd-fault", "odd-unsized"]
    assert [row[-1] for row in rows[:2]] == ["", "with a fault spec"]
    # Without sizes: no width and no size, not 0, and the accuracy is still there.
    at = header.index("Mean bytes per frame")
    assert rows[2][3] == "" and rows[2][at:-1] == ["", "", "", ""] and rows[2][4] != ""
    assert rows[2][-1].startswith("not measured: the run has no transmitted sizes; ")
    assert answer["lines"] == []


def test_a_name_that_does_not_print_cannot_reorder_a_row(root: Path) -> None:
    """The document keeps the name; what the page writes has it as the command's table does."""
    name = "=1+1|$x_1$ [a]&<b>%#{}\u202e"
    shutil.copytree(root / "predictions" / "mid-8", root / "predictions" / name)
    path = root / "predictions" / name / "run.json"
    record = {**json.loads(path.read_text(encoding="utf-8")), "run_id": name}
    path.write_text(json.dumps(record), encoding="utf-8")
    (root / "predictions" / name / "other").mkdir()  # scored on a scene that is not here
    scored = root / "predictions" / name / "two" / "metrics.json"
    shutil.copy(scored, root / "predictions" / name / "other" / "metrics.json")
    answer = _ask(_client(root), _body([name, "mid-2", "late"]))
    shown = name.replace("\u202e", "\ufffd")
    assert answer["document"]["lines"] == [["mid-2", name]]
    assert answer["lines"] == [["mid-2", shown]]
    assert [row[1] for row in answer["table"]["rows"]] == ["mid-2", "late", shown]
    assert answer["left_out"][0].startswith(f"Run {shown} was also scored on 1 scene")
    page = [answer[key] for key in ("table", "caption", "lines", "remarks", "left_out")]
    assert "\u202e" not in json.dumps(page, ensure_ascii=False)


def test_sizes_that_are_not_the_runs_own_are_refused(root: Path) -> None:
    path = root / "predictions" / "mid-8" / "one" / "transmitted.json"
    path.write_text(path.read_text(encoding="utf-8").replace("100", "101"), encoding="utf-8")
    answer = _client(root).post(URL, json=_body(["mid-8", "mid-2"]), headers=HEADERS)
    assert answer.status_code == 400 and "transmitted sizes of run 'mid-8'" in answer.text


def test_the_guards_of_the_app_cover_the_route(template: Path) -> None:
    body = _body(["mid-32", "mid-8"])
    assert _client(template).post(URL, json=body).status_code == 403
    assert _client(template, token="secret").post(URL, json=body).status_code == 401
    bad = {**body, "out": "/somewhere"}  # the caller names no folder to write to
    assert _client(template).post(URL, json=bad, headers=HEADERS).status_code == 422


def test_without_matplotlib_the_tables_come_with_the_reason(
    template: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _client(template)
    monkeypatch.setitem(sys.modules, "matplotlib", None)
    answer = _ask(client, _body(["mid-32", "mid-8"]))
    assert answer["figure_png"] is None and "coperceive[plot]" in answer["no_figure"]
    assert [Path(name).suffix for name in answer["files"]] == [".json", ".csv", ".md", ".tex"]


def test_a_scored_scene_that_is_not_open_here_is_named(root: Path) -> None:
    shutil.rmtree(root / "two")
    third = root / "predictions" / "mid-8" / "three"
    third.mkdir()
    shutil.copy(root / "predictions" / "mid-8" / "two" / "metrics.json", third / "metrics.json")
    answer = _ask(_client(root), _body(["mid-32", "mid-8"]))
    assert answer["document"]["frames"] == 2
    assert answer["left_out"] == [
        "Run mid-32 was also scored on 1 scene that is not among the scenes open here (two). "
        "It is not in this report.",
        "Run mid-8 was also scored on 2 scenes that are not among the scenes open here "
        "(three, two). They are not in this report.",
    ]
    assert answer["remarks"] == [*answer["left_out"], *answer["document"]["notes"]]


def test_a_cluster_dataset_is_read_whole_and_not_only_where_it_was_opened(
    root: Path, tmp_path: Path
) -> None:
    """The streamer runs here as a local process, as in tests/test_payload_sizes.py. No scene
    has been opened: the report fetches the tables of every scored scene, never the points."""
    wanted = _command(root, tmp_path / "report")
    argv = [sys.executable, "-m", "coperceive", "dataset", "stream", "--root", str(root)]
    stream = StreamClient(argv, timeout_s=30)
    mirror = tmp_path / "mirror"
    remote = RemoteScenes(stream, mirror, DiskCache(tmp_path / "disk-cache", 64 * 1024**2))
    try:
        client = _client(mirror, remote=remote, predictions=root / "predictions")
        answer = _ask(client, _body(RUNS))
        assert _files(answer) == wanted and answer["left_out"] == []
        assert not list(mirror.rglob("points.bin"))
    finally:
        stream.close()


def test_a_cluster_scene_that_is_not_ready_is_left_out_and_named(
    root: Path, tmp_path: Path
) -> None:
    (root / "two" / "COMPLETE.json").unlink()
    argv = [sys.executable, "-m", "coperceive", "dataset", "stream", "--root", str(root)]
    stream = StreamClient(argv, timeout_s=30)
    remote = RemoteScenes(stream, tmp_path / "mirror", DiskCache(tmp_path / "disk-cache", 1024**2))
    try:
        client = _client(tmp_path / "mirror", remote=remote, predictions=root / "predictions")
        answer = _ask(client, _body(["mid-32", "mid-8"]))
        assert answer["document"]["frames"] == 2 and len(answer["left_out"]) == 2
    finally:
        stream.close()
