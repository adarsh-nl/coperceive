# SPDX-License-Identifier: Apache-2.0
"""The viewer's agent-contribution routes (``coperceive/contributionview.py``) on the
synthetic run set of ``tests/contribution_fixture.py``.

The document is the one ``coperceive eval contribution report`` wrote beside the clean
run; every body is compared with the document's own values and the runs' match tables.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import pytest
from coperceive import contributionview
from coperceive.app.server import create_app
from fastapi.testclient import TestClient

from tests.contribution_fixture import CLEAN, RUNS, SCENE, T0, T1, write_set

SCENE_URL = f"/api/scenes/{SCENE}/contribution"
FRAME_URL = f"/api/scenes/{SCENE}/contribution/frame"
CSV_URL = f"/api/runs/{CLEAN}/contribution.csv"


@pytest.fixture
def root(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> Path:
    contributionview.clear_cache()
    scenes = tmp_path / "scenes"
    write_set(scenes, tmp_path / "contribution.csv")
    capsys.readouterr()
    return scenes


def _client(root: Path) -> Any:
    # Any on purpose: where the HTTP client's types are not installed its methods are
    # unknown to the type checker, and these tests read only status, text and JSON.
    return TestClient(create_app(root=root, token=None), raise_server_exceptions=False)


def _document(root: Path) -> dict[str, Any]:
    path = root / "predictions" / CLEAN / "contribution.json"
    return cast(dict[str, Any], json.loads(path.read_text(encoding="utf-8")))


def _rewrite(root: Path, document: dict[str, Any]) -> None:
    path = root / "predictions" / CLEAN / "contribution.json"
    path.write_text(json.dumps(document), encoding="utf-8")


def _frame(client: Any, agent_id: str, time_us: int, run_id: str = CLEAN) -> Any:
    params = {"run_id": run_id, "agent_id": agent_id, "time_us": time_us}
    return client.get(FRAME_URL, params=params)


def test_the_scene_route_serves_the_documents_numbers_and_the_scenes_part(root: Path) -> None:
    response = _client(root).get(SCENE_URL, params={"run_id": CLEAN})
    assert response.status_code == 200, response.text
    body = response.json()
    document = _document(root)
    assert (body["clean_run"], body["scene_id"]) == (CLEAN, SCENE)
    for key in ("evaluation", "moved_m", "difference", "measure"):
        assert body[key] == document[key], key
    assert [agent["agent_id"] for agent in body["agents"]] == ["car-b", "rsu"]
    for served, agent in zip(body["agents"], document["agents"], strict=True):
        for key in contributionview.AGENT_KEYS:
            assert served[key] == agent[key], key
        (scene,) = agent["scenes"]
        outputs = [{k: v for k, v in item.items() if k != "changes"} for item in scene["outputs"]]
        assert served["scene"] == {"ego": "ego", "outputs": outputs}
        assert served["not_run"] is None
    # Changes of the ego's result: car-b at 0 us only; rsu at 0 us and at 100000 us (C lost
    # where rsu has no pose, so it was not left out there).
    assert [agent["change_times_us"] for agent in body["agents"]] == [[T0], [T0, T1]]
    assert body["agents"][0]["measure"] == 1.0 and body["agents"][1]["measure"] == -1.0


def test_the_frame_route_gives_each_listed_change_with_both_runs_boxes(root: Path) -> None:
    client = _client(root)
    body = _frame(client, "car-b", T0).json()
    assert (body["clean_run"], body["agent_id"], body["run"]) == (CLEAN, "car-b", RUNS["car-b"])
    (output,) = _document(root)["agents"][0]["scenes"][0]["outputs"]
    assert [change["change"] for change in body["changes"]] == ["moved", "lost", "gained"]
    for served, listed in zip(body["changes"], output["changes"], strict=True):
        assert (served["output_agent_id"], served["source"]) == ("ego", "fused")
        assert {key: served[key] for key in listed} == listed
    moved, lost, gained = body["changes"]
    assert moved["box_all"]["center"] == [30.0, 0.0, 0.0]
    assert moved["box_without"]["center"] == [31.0, 0.0, 0.0]
    assert lost["box_all"]["center"] == [20.0, 0.0, 0.0] and lost["box_without"] is None
    assert gained["box_all"] is None and gained["box_without"]["center"] == [0.0, -50.0, 0.0]
    # The box is the frame route's row of that run, drawn the same way.
    rows = client.get(
        f"/api/scenes/{SCENE}/predictions/{RUNS['car-b']}/frame", params={"time_us": T0}
    ).json()["rows"]
    (row,) = [r for r in rows if r["kind"] == "prediction" and r["row"] == gained["row_without"]]
    assert gained["box_without"] == {key: row[key] for key in contributionview.BOX_KEYS}
    assert len(gained["box_without"]["lines"]) == 72
    assert _frame(client, "car-b", T1).json()["changes"] == []
    (late,) = _frame(client, "rsu", T1).json()["changes"]
    assert (late["change"], late["agent_present"], late["box_all"]["center"]) == (
        "lost",
        False,
        [30.0, 0.0, 0.0],
    )


def test_the_table_export_is_the_reports_csv_byte_for_byte(root: Path) -> None:
    response = _client(root).get(CSV_URL)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/csv")
    assert response.content == (root.parent / "contribution.csv").read_bytes()


def test_the_api_description_covers_both_bodies(root: Path) -> None:
    api = create_app(root=root, token=None).openapi()
    for path, name in ((SCENE_URL, "ContributionView"), (FRAME_URL, "ContributionFrame")):
        templated = path.replace(SCENE, "{scene_id}")
        body = api["paths"][templated]["get"]["responses"]["200"]["content"]["application/json"]
        assert body["schema"] == {"$ref": f"#/components/schemas/{name}"}
    csv = api["paths"]["/api/runs/{run_id}/contribution.csv"]["get"]["responses"]["200"]
    assert csv["content"] == {"text/csv": {"schema": {"type": "string"}}}


def test_without_a_document_the_routes_say_how_to_write_one(root: Path) -> None:
    client = _client(root)
    other = RUNS["rsu"]
    for response in (
        client.get(SCENE_URL, params={"run_id": other}),
        _frame(client, "car-b", T0, run_id=other),
        client.get(f"/api/runs/{other}/contribution.csv"),
    ):
        assert response.status_code == 404
        detail = response.json()["detail"]
        assert f"run {other!r} has no contribution document" in detail
        assert f"coperceive eval contribution report {other} RUN..." in detail
        assert f"--json PREDICTIONS/{other}/contribution.json" in detail
        assert "for a cluster run: on the cluster, then choose Open predictions again" in detail


def _not_json(path: Path) -> None:
    path.write_text("{", encoding="utf-8")


def _not_a_document(path: Path) -> None:
    path.write_text(json.dumps({"format": "x"}), encoding="utf-8")


def _too_deep(path: Path) -> None:
    path.write_text("[" * 100_000, encoding="utf-8")


def _too_large_a_number(path: Path) -> None:
    path.write_text(json.dumps({"moved_m": 10**400}), encoding="utf-8")


DAMAGE: list[tuple[str, Callable[[Path], None], str]] = [
    ("not json", _not_json, "cannot be read as JSON"),
    ("too deep", _too_deep, "cannot be read as JSON"),
    ("number", _too_large_a_number, "document (a number in it is too large)"),
    ("checker", _not_a_document, "document ($: missing format_version and 7 more)"),
]


@pytest.mark.parametrize(("name", "damage", "said"), DAMAGE, ids=[item[0] for item in DAMAGE])
def test_a_document_the_checker_refuses_is_never_served(
    root: Path, name: str, damage: Callable[[Path], None], said: str
) -> None:
    damage(root / "predictions" / CLEAN / "contribution.json")
    client = _client(root)
    for response in (
        client.get(SCENE_URL, params={"run_id": CLEAN}),
        _frame(client, "car-b", T0),
        client.get(CSV_URL),
    ):
        assert response.status_code == 409, name
        detail = response.json()["detail"]
        assert said in detail and "beside run 'clean' cannot be shown" in detail
        assert "coperceive eval contribution report clean" in detail


def test_a_document_of_another_clean_run_is_refused(root: Path) -> None:
    document = _document(root)
    document["clean_run"] = "elsewhere"
    _rewrite(root, document)
    response = _client(root).get(SCENE_URL, params={"run_id": CLEAN})
    assert response.status_code == 409
    assert "it is the document of clean run 'elsewhere'" in response.json()["detail"]


def test_a_box_the_runs_no_longer_hold_is_refused_and_a_new_document_is_read(root: Path) -> None:
    client = _client(root)
    assert _frame(client, "car-b", T0).status_code == 200
    document = _document(root)
    document["agents"][0]["scenes"][0]["outputs"][0]["changes"][0]["score_all"] = 0.123
    _rewrite(root, document)
    response = _frame(client, "car-b", T0)
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert "box 2 of run 'clean' at 0 us is not the box it lists" in detail
    # Another agent's sample does not read that change.
    assert _frame(client, "rsu", T0).status_code == 200


def test_unknown_agents_and_bad_ids_are_refused(root: Path) -> None:
    client = _client(root)
    unknown = _frame(client, "nobody", T0)
    assert unknown.status_code == 404
    assert "has no agent 'nobody' (it has 'car-b', 'rsu')" in unknown.json()["detail"]
    for bad in ("..", ".hidden", "a\\b"):
        assert client.get(SCENE_URL, params={"run_id": bad}).status_code == 400, bad
        assert _frame(client, "car-b", T0, run_id=bad).status_code == 400, bad
    assert client.get(SCENE_URL).status_code == 422  # the run is required
    elsewhere = client.get("/api/scenes/no-such-scene/contribution", params={"run_id": CLEAN})
    assert elsewhere.status_code == 404


def test_the_routes_write_nothing(root: Path) -> None:
    def listing() -> list[tuple[str, int, int]]:
        files = sorted(p for p in root.rglob("*") if p.is_file() and p.name != "jobs.sqlite")
        return [(str(path), path.stat().st_size, path.stat().st_mtime_ns) for path in files]

    client = _client(root)
    before = listing()
    assert client.get(SCENE_URL, params={"run_id": CLEAN}).status_code == 200
    assert _frame(client, "rsu", T1).status_code == 200
    assert client.get(CSV_URL).status_code == 200
    assert listing() == before
