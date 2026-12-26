# SPDX-License-Identifier: Apache-2.0
"""GET /api/predictions/{run_id}/failures: `coperceive eval failures --from-scores` as a route,
and the per-request bin flags of that command."""

from __future__ import annotations

import json
import os
import re
import shutil
from dataclasses import replace
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import pytest
from coperceive import evalview
from coperceive.app.server import create_app
from coperceive.cli import main
from coperceive.evaluation.contribution import drop_spec
from coperceive.evaluation.predictions import read_boxes, read_run_meta, write_run
from coperceive.store import read_scene
from fastapi.testclient import TestClient

from tests.test_eval_compare import SCENE, evaluate_run, prepare_breakdown_scene

ALL = "distance,occlusion,agents,class,pose_disagreement,timing_gap"
REPO = Path(__file__).resolve().parents[1]


def _client(root: Path, predictions: Path | None = None) -> Any:
    # Any on purpose: without httpx's types in the environment the client's methods are
    # unknown to the type checker, and the tests below only read status, text and JSON.
    return TestClient(create_app(root=root, token=None, predictions=predictions))


def _library(tmp_path: Path) -> Path:
    evalview.clear_cache()
    root = prepare_breakdown_scene(tmp_path)
    for run_id in ("det-a", "det-b", "det-c"):
        evaluate_run(root, run_id)
    return root


def _url(run_id: str, **query: object) -> str:
    return f"/api/predictions/{run_id}/failures?{urlencode(query)}"


def _command(
    root: Path, run_id: str, flags: list[str], capsys: pytest.CaptureFixture[str]
) -> tuple[dict[str, Any], list[str]]:
    capsys.readouterr()
    main(["eval", "failures", run_id, "--root", str(root), "--from-scores", *flags, "--json", "-"])
    captured = capsys.readouterr()
    return json.loads(captured.out), [line for line in captured.err.splitlines() if line]


def test_the_route_answers_what_eval_failures_from_scores_prints(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _library(tmp_path)
    # det-c under a preset and det-b under none: the delta carries the preset warning.
    main(["eval", "run", "det-c", "--root", str(root), "--preset", "coperceive-default-v1"])
    weights = tmp_path / "weights.json"
    weights.write_text('{"near_weight": 3.0, "class_weights": {"car": 1.5}}', encoding="utf-8")
    client = _client(root)

    def no_points(path: Path) -> object:
        raise AssertionError(f"point data was read: {path}")

    monkeypatch.setattr("coperceive.store._read_points", no_points)
    cases: list[tuple[str, dict[str, object], list[str]]] = [
        ("det-a", {}, []),
        ("det-a", {"group_by": ALL}, ["--group-by", ALL]),
        (
            "det-a",
            {"top": 1, "named_list": "tag:occluded_miss"},
            ["--top", "1", "--list", "tag:occluded_miss"],
        ),
        (
            "det-a",
            {"group_by": "distance,class", "named_list": "bucket:distance=50m+"},
            ["--group-by", "distance,class", "--list", "bucket:distance=50m+"],
        ),
        (
            "det-a",
            {
                "group_by": "distance,occlusion,pose_disagreement,timing_gap",
                "distance_bins": "0,10,45",
                "visibility_bins": "0.5",
                "pose_bins": "0,0.5",
                "timing_bins": "0,5",
                "weights": weights.read_text(encoding="utf-8"),
            },
            [
                "--group-by=distance,occlusion,pose_disagreement,timing_gap",
                "--distance-bins=0,10,45",
                "--visibility-bins=0.5",
                "--pose-bins=0,0.5",
                "--timing-bins=0,5",
                "--weights",
                str(weights),
            ],
        ),
        (
            "det-c",
            {"against": "det-b", "group_by": "class"},
            ["--against", "det-b", "--group-by", "class"],
        ),
    ]
    for run_id, query, flags in cases:
        response = client.get(_url(run_id, **query))
        assert response.status_code == 200, (query, response.text)
        body = response.json()
        document, said = _command(root, run_id, flags, capsys)
        assert body["failures"] == document, query
        assert body["notes"] == said, query
        assert body["against_without_agent"] is None
    # Version 1 stays version 1: no key of version 2 is added to the plain ranking.
    plain = client.get(_url("det-a")).json()["failures"]
    assert plain["format_version"] == 1 and "totals" not in plain and "list" not in plain
    # The bins and weights asked for are the ones in the document.
    echoed = client.get(_url("det-a", **cases[4][1])).json()["failures"]
    causes = echoed["groups"]["causes"]
    assert [causes[name]["edges"] for name in ("distance", "pose_disagreement", "timing_gap")] == [
        [0.0, 10.0, 45.0],
        [0.0, 0.5],
        [0.0, 5.0],
    ]
    assert causes["occlusion"]["edges"] == [0.5]
    assert echoed["weights"]["near_weight"] == 3.0 and echoed["weights"]["class_weights"] == {
        "car": 1.5
    }
    delta = client.get(_url("det-c", against="det-b")).json()
    assert delta["failures"]["list"]["name"] == "run-delta"
    assert any(note.startswith("warning: runs 'det-c' and 'det-b'") for note in delta["notes"])

    # Without outcomes.json the note of the command comes with the answer, word for word.
    (root / "predictions" / "det-a" / SCENE / "outcomes.json").unlink()
    body = client.get(_url("det-a", group_by="distance")).json()
    document, said = _command(root, "det-a", ["--group-by", "distance"], capsys)
    assert body["failures"] == document and document["distance_source"] == "unavailable"
    assert body["notes"] == said and said[0].startswith("note: run 'det-a' has no stored")


def test_bad_requests_are_refused_with_the_commands_words(tmp_path: Path) -> None:
    root = _library(tmp_path)
    predictions = root / "predictions"
    # A run with predictions that was never evaluated.
    meta = replace(read_run_meta(predictions, "det-c"), run_id="det-e")
    write_run(predictions, "det-e", meta, read_boxes(predictions, "det-c", SCENE))
    client = _client(root)
    for run_id, query, status, words in (
        (".hidden", {}, 400, "is not a directory name"),
        ("det-a", {"against": "a\\b"}, 400, "is not a directory name"),
        ("det-z", {}, 404, "no run 'det-z' under the predictions root"),
        ("det-a", {"against": "det-z"}, 404, "no run 'det-z'"),
        ("det-a", {"latency_run": "det-z"}, 404, "no run 'det-z'"),
        ("det-e", {}, 404, "run 'det-e' has no evaluated scene in this library"),
        ("det-a", {"group_by": "distance,weather"}, 400, "unknown cause 'weather'"),
        ("det-a", {"named_list": "tag:nope"}, 400, "unknown list 'tag:nope'"),
        ("det-a", {"named_list": "fusion-worse", "against": "det-b"}, 400, "not both"),
        ("det-a", {"pose_bins": "0,1"}, 400, "--pose-bins needs --group-by pose_disagreement"),
        (
            "det-a",
            {"group_by": "timing_gap", "timing_bins": "1,5"},
            400,
            "--timing-bins must start at 0",
        ),
        ("det-a", {"group_by": "occlusion", "visibility_bins": "0,0.5"}, 400, "between 0 and 1"),
        ("det-a", {"group_by": "distance", "distance_bins": "0,x"}, 400, "comma-separated numbers"),
        ("det-a", {"weights": "{"}, 400, "weights: "),
        ("det-a", {"weights": "[1]"}, 400, "weights must be a JSON object"),
        ("det-a", {"weights": '{"nope": 1}'}, 400, "unknown failure weight 'nope'"),
        ("det-a", {"top": 0}, 400, "--top must be at least 1"),
        ("det-a", {"latency_run": "det-b"}, 400, "has no latency perturbation"),
    ):
        response = client.get(_url(run_id, **query))
        assert response.status_code == status, (run_id, query, response.text)
        assert words in response.json()["detail"], (run_id, query, response.text)
    # A misspelt flag is refused, not answered with the default.
    assert client.get(_url("det-a", group_bye="distance")).status_code == 422
    elsewhere = tmp_path / "empty"
    elsewhere.mkdir()
    response = _client(elsewhere).get(_url("det-a"))
    assert (response.status_code, response.json()["detail"]) == (404, "no predictions root")


def test_scene_tables_are_read_once_per_scene_until_they_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _library(tmp_path)
    client = _client(root)
    reads: list[Path] = []

    def counted(path: Path, *, points: bool = True) -> object:
        assert points is False
        reads.append(path)
        return read_scene(path, points=False)

    monkeypatch.setattr("coperceive.evalview.read_scene", counted)
    # The stored-score causes open no scene at all.
    assert client.get(_url("det-a", group_by="distance,occlusion,agents,class")).status_code == 200
    assert reads == []
    first = client.get(_url("det-a", group_by="pose_disagreement")).json()
    assert len(reads) == 1
    # Another request, and another run on the same scene: the scene's measures are kept.
    assert client.get(_url("det-a", group_by="timing_gap")).status_code == 200
    assert client.get(_url("det-b", group_by="pose_disagreement")).status_code == 200
    assert len(reads) == 1
    # A changed table is read again, and gives the same answer as before when it is the same.
    table = root / SCENE / "annotations.parquet"
    stat = table.stat()
    os.utime(table, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
    again = client.get(_url("det-a", group_by="pose_disagreement")).json()
    assert len(reads) == 2 and again == first


def test_against_a_run_that_leaves_one_agent_out_names_the_agent(tmp_path: Path) -> None:
    root = _library(tmp_path)
    predictions = root / "predictions"
    without = drop_spec("uav").to_json()

    def record(run_id: str) -> None:
        # The fault spec as `coperceive model run --perturb` records it in run.json.
        path = predictions / run_id / "run.json"
        document = json.loads(path.read_text(encoding="utf-8"))
        document["provenance"] = {"perturbation": without}
        path.write_text(json.dumps(document), encoding="utf-8")

    record("det-b")
    client = _client(root)
    body = client.get(_url("det-c", against="det-b")).json()
    assert body["against_without_agent"] == "uav"
    assert body["failures"]["list"]["against"] == "det-b"
    # Nothing to name without a second run, or when this run applied a fault itself.
    assert client.get(_url("det-c")).json()["against_without_agent"] is None
    assert client.get(_url("det-b", against="det-c")).json()["against_without_agent"] is None
    record("det-c")
    assert client.get(_url("det-c", against="det-b")).json()["against_without_agent"] is None


def _copy_lists() -> tuple[list[str], list[str]]:
    """The run files and per-scene files the desktop app's Open run copies from the cluster
    (``RUN_FILES`` and ``SCENE_FILES`` in ``src-tauri/src/run_predictions.rs``)."""
    source = (REPO / "src-tauri" / "src" / "run_predictions.rs").read_text(encoding="utf-8")
    run_file = re.search(r'pub const RUN_FILE: &str = "([^"]+)";', source)
    run_files = re.search(r"pub const RUN_FILES: \[&str; \d+\] = \[([^\]]*)\];", source)
    scene_files = re.search(r"pub const SCENE_FILES: \[&str; \d+\] = \[([^\]]*)\];", source)
    assert run_file and run_files and scene_files
    items = re.findall(r'RUN_FILE\b|"[^"]+"', run_files.group(1))
    run = [run_file.group(1) if item == "RUN_FILE" else item.strip('"') for item in items]
    return run, re.findall(r'"([^"]+)"', scene_files.group(1))


def test_a_run_the_app_copied_has_the_failure_groups_of_the_run_on_the_cluster(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Open run (Run history, Job watch, a sweep's cell) copies a run from the cluster into
    the app's own predictions folder, and the viewer's Failures section asks the local server
    for its groups. They are the groups `eval failures --from-scores` gives for the run where
    it was evaluated: the copy brings each scene's outcomes.json (the objects' distances) and
    the run's perturbation.json (its fault, when run.json has none)."""
    root = _library(tmp_path)
    run = root / "predictions" / "det-a"
    fault = {"seed": 0, "pose_noise_xy": 0.5}
    (run / "perturbation.json").write_text(json.dumps(fault), encoding="utf-8")
    (run / "environment.json").write_text("{}", encoding="utf-8")
    run_files, scene_files = _copy_lists()
    copy = tmp_path / "app-predictions"
    (copy / "det-a").mkdir(parents=True)
    for name in run_files:
        if (run / name).is_file():
            shutil.copy2(run / name, copy / "det-a" / name)
    for scene in (path for path in run.iterdir() if path.is_dir()):
        for name in scene_files:
            if (scene / name).is_file():
                (copy / "det-a" / scene.name).mkdir(exist_ok=True)
                shutil.copy2(scene / name, copy / "det-a" / scene.name / name)
    assert (copy / "det-a" / SCENE / "outcomes.json").is_file()
    assert not (copy / "det-a" / "environment.json").exists()
    body = _client(root, copy).get(_url("det-a", group_by=ALL)).json()
    document, said = _command(root, "det-a", ["--group-by", ALL], capsys)
    assert document["distance_source"] == "outcomes"
    assert document["groups"]["run_perturbation"] == fault
    assert body["failures"] == document
    assert body["notes"] == said


def test_the_command_takes_bins_per_request_and_refuses_bins_it_cannot_use(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _library(tmp_path)
    document, _said = _command(
        root, "det-a", ["--group-by", "distance", "--distance-bins", "0,45"], capsys
    )
    distance = document["groups"]["causes"]["distance"]
    assert distance["edges"] == [0.0, 45.0]
    # The pedestrian miss at 40 m; the car miss and the false positive lie beyond 45 m.
    assert {item["bucket"]: item["misses"] for item in distance["buckets"]} == {
        "0-45m": 1,
        "45m+": 1,
    }
    for flags, words in (
        (["--pose-bins", "0,1"], "--pose-bins needs --group-by pose_disagreement"),
        (["--group-by", "distance", "--distance-bins", "5,10"], "must start at 0"),
        (["--group-by", "distance", "--distance-bins", "0,10,10"], "strictly increasing"),
    ):
        with pytest.raises(SystemExit) as caught:
            main(["eval", "failures", "det-a", "--root", str(root), *flags])
        assert caught.value.code == 1
        assert words in capsys.readouterr().err


def test_the_route_and_its_document_are_in_the_openapi_description(tmp_path: Path) -> None:
    api = create_app(root=tmp_path, token=None).openapi()
    route = api["paths"]["/api/predictions/{run_id}/failures"]["get"]
    answer = route["responses"]["200"]["content"]["application/json"]["schema"]
    assert answer == {"$ref": "#/components/schemas/FailureMinerView"}
    parameters = {item["name"] for item in route["parameters"]}
    assert {"run_id", "group_by", "named_list", "against", "top", "weights"} <= parameters
    assert {"distance_bins", "visibility_bins", "pose_bins", "timing_bins"} <= parameters
    document = api["components"]["schemas"]["FailuresDocument"]["properties"]
    # The named list is `list` in the document, as `eval failures` writes it.
    assert "list" in document and "list_" not in document
