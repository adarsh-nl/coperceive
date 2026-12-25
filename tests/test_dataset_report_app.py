# SPDX-License-Identifier: Apache-2.0
"""The dataset report of the app: ``coperceive dataset app``, the server's routes and their
answer. Every scene, label and folder name is made up."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pytest
from coperceive.app.server import create_app
from coperceive.cli import main
from coperceive.dataset_stats import app as report_app
from coperceive.dataset_stats.spec import SIDECAR, DatasetStatsError
from fastapi.testclient import TestClient

from tests.dataset_stats_fixture import agreeing_scene, known_scene, write_root

_HEADERS = {"Authorization": "Bearer secret", "X-Coperceive-Request": "1"}
LIST = "/api/dataset-stats"
REPORT = "/api/dataset-stats/report"


def _client(root: Path) -> Any:
    # Any on purpose: the tests read only status codes and JSON bodies.
    return TestClient(create_app(root=root, token="secret"))


def _stats(folder: Path, label: str, *scenes: Any) -> Path:
    """Scenes in ``folder`` and their statistics in the folder's default place."""
    write_root(folder, *scenes)
    main(["dataset", "stats", str(folder), "--label", label])
    return folder / SIDECAR


def _library(tmp_path: Path) -> Path:
    """A library: statistics of the folder itself (which holds one scene), of two dataset
    folders and of a broken one; a dataset folder without statistics, and two folders the
    scene lists skip."""
    root = tmp_path / "library"
    _stats(root, "whole library", known_scene())
    _stats(root / "south", "south set", known_scene(last_height=2.6))
    _stats(root / "north", "north set", known_scene(), agreeing_scene())
    (root / "broken" / SIDECAR).parent.mkdir(parents=True)
    (root / "broken" / SIDECAR).write_text("{not json", encoding="utf-8")
    write_root(root / "plain", agreeing_scene())
    for hidden in (".hidden", "epsilon.partial"):
        (root / hidden / SIDECAR).parent.mkdir(parents=True)
        (root / hidden / SIDECAR).write_bytes((root / "north" / SIDECAR).read_bytes())
    return root


def _printed(capsys: pytest.CaptureFixture[str], *args: str) -> dict[str, Any]:
    capsys.readouterr()
    main(["dataset", "app", *args])
    out = capsys.readouterr().out
    assert out.isascii(), "the answer is ASCII whatever the pipe's encoding"
    return json.loads(out)


def test_the_list_names_each_document_with_its_folder_label_and_totals(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _library(tmp_path)
    listed = _printed(capsys, str(root), "list")["documents"]
    # The folder itself first, then by name; the scene folder alpha has no statistics.
    assert [row["folder"] for row in listed] == [".", "broken", "north", "south"]
    first, north = listed[0], listed[2]
    assert (first["label"], first["problem"], first["unreadable"]) == ("whole library", None, 0)
    assert north["label"] == "north set"
    assert north["totals"] == {"scenes": 2, "samples": 4, "agents": 4, "boxes": 7}
    broken = listed[1]
    assert (broken["label"], broken["totals"], broken["unreadable"]) == (None, None, None)
    assert broken["problem"] == (
        "The statistics document of the folder broken is not a statistics document in JSON. "
        "Write it again with `coperceive dataset stats` on that folder."
    )


def test_a_folder_that_cannot_be_looked_into_is_listed_with_what_to_do(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _library(tmp_path)
    shut = root / "north" / SIDECAR
    is_file = Path.is_file

    def refusing(path: Path) -> bool:
        if path == shut:
            raise PermissionError(13, "Permission denied")
        return is_file(path)

    monkeypatch.setattr(Path, "is_file", refusing)
    listed = cast(list[dict[str, Any]], report_app.answer(root, "list")["documents"])
    north = next(row for row in listed if row["folder"] == "north")
    assert (north["label"], north["totals"]) == (None, None)
    assert north["problem"] == (
        "The statistics document of the folder north cannot be looked for (Permission denied). "
        "Check that you may open that folder, then look again."
    )
    reply = report_app.answer(root, "report", ["north", "south"])
    assert reply["html"] is None and reply["error"] == north["problem"]


def test_the_report_is_the_page_dataset_diff_writes_for_the_same_documents(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _library(tmp_path)
    reply = _printed(capsys, str(root), "report", "--folder=south", "--folder=north")
    page = tmp_path / "report.html"
    main(["dataset", "diff", str(root / "south"), str(root / "north"), "--html", str(page)])
    assert reply["html"].encode("utf-8") == page.read_bytes()
    assert (reply["folders"], reply["labels"]) == (["south", "north"], ["south set", "north set"])
    assert reply["error"] is None and "totals" in reply["differing"]
    # The folder itself is chosen as ".", and the order decides the reference.
    reply = _printed(capsys, str(root), "report", "--folder=.", "--folder=south")
    assert reply["labels"] == ["whole library", "south set"]
    assert "The first dataset, whole library, is the reference" in reply["html"]


@pytest.mark.parametrize(
    ("folders", "expected"),
    [
        (["north"], "Choose at least two statistics documents to compare."),
        ([], "Choose at least two statistics documents to compare."),
        (["north", "north"], "The statistics of the folder north are chosen twice."),
        (["north", "broken"], "The statistics document of the folder broken is not a"),
        (["north", "plain"], "There is no statistics document in the folder plain. Look at"),
        # A name is compared with the folders listed, never joined into a path.
        (["north", "../outside"], "There is no statistics document in the folder ../outside."),
        (["north", "north/.."], "There is no statistics document in the folder north/..."),
        (["north", ".hidden"], "There is no statistics document in the folder .hidden."),
        (["north", "-x"], "There is no statistics document in the folder -x."),
    ],
)
def test_a_report_that_cannot_be_made_says_why_and_what_to_do(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], folders: list[str], expected: str
) -> None:
    root = _library(tmp_path)
    _stats(tmp_path / "outside", "outside", known_scene())
    reply = _printed(capsys, str(root), "report", *[f"--folder={name}" for name in folders])
    assert reply["html"] is None and reply["labels"] == [] and reply["differing"] == []
    assert reply["folders"] == folders
    assert reply["error"].startswith(expected), reply["error"]


def test_folder_names_with_spaces_quotes_dollars_backticks_accents_or_a_leading_dash_work(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "library"
    odd, dash = 'données "a" $x `y`', "-lead"
    _stats(root / odd, "odd set", known_scene())
    _stats(root / dash, "dash set", known_scene(last_height=2.6))
    client = _client(root)
    listed = _printed(capsys, str(root), "list")
    assert [row["folder"] for row in listed["documents"]] == [dash, odd]
    assert client.get(LIST, headers=_HEADERS).json() == listed
    for first, second in ((odd, dash), (dash, odd)):
        reply = _printed(capsys, str(root), "report", f"--folder={first}", f"--folder={second}")
        page = tmp_path / "report.html"
        main(["dataset", "diff", str(root / first), str(root / second), "--html", str(page)])
        assert reply["error"] is None and reply["folders"] == [first, second]
        assert reply["html"].encode("utf-8") == page.read_bytes()
        routed = client.post(REPORT, headers=_HEADERS, json={"folders": [first, second]})
        assert routed.status_code == 200 and routed.json() == reply
    # A name that is not listed is named in the sentence, still printed as ASCII.
    reply = _printed(capsys, str(root), "report", f"--folder={odd}", "--folder=ünknown $y")
    assert reply["error"].startswith("There is no statistics document in the folder ünknown $y.")


def test_documents_with_other_timing_limits_are_refused_as_dataset_diff_refuses_them(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _library(tmp_path)
    file = root / "south" / SIDECAR
    document = json.loads(file.read_text(encoding="utf-8"))
    document["timing"]["gap_factor"] = 3.0
    file.write_text(json.dumps(document), encoding="utf-8")
    reply = _printed(capsys, str(root), "report", "--folder=north", "--folder=south")
    assert reply["html"] is None
    assert reply["error"].startswith(
        "Statistics document 2 (south set) was computed with other timing limits than document "
        "1 (north set): gap_factor 1.5 and 3.0"
    )


def test_routes_answer_what_the_command_prints(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _library(tmp_path)
    client = _client(root)
    listed = client.get(LIST, headers=_HEADERS)
    assert listed.status_code == 200
    assert listed.json() == _printed(capsys, str(root), "list")
    for folders in (["north", "south"], [".", "broken"], ["north"]):
        reply = client.post(REPORT, headers=_HEADERS, json={"folders": folders})
        assert reply.status_code == 200
        flags = [f"--folder={name}" for name in folders]
        assert reply.json() == _printed(capsys, str(root), "report", *flags)
    # A report is a POST: without the app's request header the guard refuses it.
    refused = client.post(REPORT, headers={"Authorization": "Bearer secret"}, json={"folders": []})
    assert refused.status_code == 403
    too_many = client.post(REPORT, headers=_HEADERS, json={"folders": ["a"] * 65})
    assert too_many.status_code == 422


def test_a_folder_on_a_cluster_or_in_a_bundle_has_no_dataset_report(tmp_path: Path) -> None:
    root = _library(tmp_path)
    client = _client(root)
    client.app.state.remote = object()
    for reply in (
        client.get(LIST, headers=_HEADERS),
        client.post(REPORT, headers=_HEADERS, json={"folders": ["north", "south"]}),
    ):
        assert reply.status_code == 400
        assert reply.json()["detail"].startswith(
            "The dataset report reads statistics documents in a folder on this computer."
        )


def test_the_command_refuses_what_it_cannot_answer(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _library(tmp_path)
    with pytest.raises(SystemExit) as raised:
        main(["dataset", "app", str(root), "list", "--folder=north"])
    assert raised.value.code == 2
    assert capsys.readouterr().err == (
        "coperceive dataset app: list takes no --folder. Leave --folder out, or ask for a report.\n"
    )
    missing = tmp_path / "nowhere"
    with pytest.raises(SystemExit) as raised:
        main(["dataset", "app", str(missing), "list"])
    assert raised.value.code == 1
    err = capsys.readouterr().err
    assert err.startswith(f"coperceive dataset app: The folder {missing} cannot be read (")
    assert err.endswith("that you may read it, or choose another folder.\n")


def test_the_answer_reads_documents_only_and_writes_nothing(tmp_path: Path) -> None:
    root = _library(tmp_path)
    before = sorted(
        (str(path), path.stat().st_mtime_ns) for path in root.rglob("*") if path.is_file()
    )
    report_app.answer(root, "list")
    report_app.answer(root, "report", ["north", "south"])
    after = sorted(
        (str(path), path.stat().st_mtime_ns) for path in root.rglob("*") if path.is_file()
    )
    assert after == before
    with pytest.raises(DatasetStatsError, match="no request named 'build'"):
        report_app.answer(root, "build")


def test_a_label_with_markup_is_escaped_in_the_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "library"
    _stats(root / "one", '<img src=x onerror="alert(1)">', known_scene())
    _stats(root / "two", "two", known_scene())
    reply = _printed(capsys, str(root), "report", "--folder=one", "--folder=two")
    assert "<img" not in reply["html"]
    assert "&lt;img src=x onerror=&quot;alert(1)&quot;&gt;" in reply["html"]
    assert reply["labels"][0] == '<img src=x onerror="alert(1)">'
