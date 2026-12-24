# SPDX-License-Identifier: Apache-2.0
"""GET /api/scenes/{scene_id}/disagreement: the viewer's route over scene_disagreement."""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import coperceive.disagreement as disagreement
import pytest
from coperceive.app.server import create_app
from coperceive.diagnostics import shared_objects
from coperceive.disagreement import (
    VIEW_MAX_RECORDS,
    DisagreementThresholds,
    SceneDisagreement,
    pair_gate_m,
    scene_disagreement,
)
from coperceive.model import Annotation, BoxFrame, Scene
from coperceive.remote_view.client import StreamRefused
from coperceive.remote_view.scenes import DiskCache, RemoteScenes
from coperceive.se3 import SE3
from coperceive.seen_by import adapter_name
from coperceive.store import read_scene, write_scene
from fastapi.testclient import TestClient

from tests.disagreement_fixture import KINDS, SCORES, TIMES_US, disagreement_scene

SCENE = "disagree-000"


def _client(root: Path, *scenes: Scene) -> Any:
    # Any on purpose: without httpx's types in the environment the client's methods are
    # unknown to the type checker, and the tests below only read status, text and JSON.
    for scene in scenes or (disagreement_scene(SCENE),):
        write_scene(scene, root / scene.scene_id)
        (root / scene.scene_id / "COMPLETE.json").write_text("{}\n", encoding="utf-8")
    return TestClient(create_app(root=root, token=None))


def _url(time_us: int, **query: object) -> str:
    extra = "".join(f"&{key}={value}" for key, value in query.items())
    return f"/api/scenes/{SCENE}/disagreement?time_us={time_us}{extra}"


def _expected(root: Path, limits: DisagreementThresholds | None = None) -> SceneDisagreement:
    return scene_disagreement(read_scene(root / SCENE, points=False), thresholds=limits)


def test_the_route_answers_what_scene_disagreement_finds_at_every_sample(tmp_path: Path) -> None:
    client = _client(tmp_path)
    expected = _expected(tmp_path)
    for time_us, score, kinds in zip(TIMES_US, SCORES, KINDS, strict=True):
        response = client.get(_url(time_us))
        assert response.status_code == 200, response.text
        body = response.json()
        wanted = [record.to_json() for record in expected.records if record.time_us == time_us]
        assert [entry["record"] for entry in body["records"]] == wanted
        assert [entry["record"]["kind"] for entry in body["records"]] == list(kinds)
        assert body["sample"] == {"time_us": time_us, "score": score, "counts": _counts(wanted)}
        assert body["records_total"] == len(kinds) and body["records_omitted"] == 0
        assert body["time_us"] == time_us and body["max_records"] == VIEW_MAX_RECORDS
        assert body["samples"] == [
            {"time_us": item.time_us, "score": item.score} for item in expected.samples
        ]
        assert body["score"] == expected.score == 4.0
        assert body["counts"] == expected.counts
        assert body["thresholds"] == DisagreementThresholds().to_json()
        assert body["agents"] == ["a", "b"] and body["seen_by"]["available"] is False
        assert body["score_rule"]["weights"] == dict(disagreement.SCORE_WEIGHTS)


def _counts(rows: list[dict[str, object]]) -> dict[str, int]:
    counts = dict.fromkeys(disagreement.COUNT_KEYS, 0)
    for row in rows:
        if row["kind"] == "presence":
            counts[f"presence_{row['listed_adjacent']}"] += 1
        else:
            counts[str(row["kind"])] += 1
    return counts


def test_each_record_names_its_boxes_in_the_frame_document(tmp_path: Path) -> None:
    client = _client(tmp_path)
    for time_us in TIMES_US:
        frame = client.get(f"/api/scenes/{SCENE}/frame?time_us={time_us}").json()
        for entry in client.get(_url(time_us)).json()["records"]:
            record = entry["record"]
            if record["kind"] == "timing":
                assert entry["box_a"] is None and entry["box_b"] is None
                assert entry["pair_gate_m"] is None
                continue
            box_a = frame["boxes"][entry["box_a"]]
            assert box_a["agent_id"] == record["agent_a"]
            assert box_a["track_id"] == record["track_id_a"]
            assert box_a["center"] == record["center_a"]
            if record["kind"] == "presence":
                assert entry["box_b"] is None and entry["pair_gate_m"] is None
                continue
            box_b = frame["boxes"][entry["box_b"]]
            assert box_b["agent_id"] == record["agent_b"]
            assert box_b["track_id"] == record["track_id_b"]
            assert entry["pair_gate_m"] == pair_gate_m(DisagreementThresholds(), 4.0, 4.0) == 2.0


def test_an_id_pair_beyond_the_pairing_gate_is_counted(tmp_path: Path) -> None:
    client = _client(tmp_path)
    body = client.get(_url(200_000)).json()
    (entry,) = body["records"]
    assert entry["record"]["match"] == "shared_track"
    assert entry["record"]["center_m"] == 25.0 > entry["pair_gate_m"] == 2.0
    assert body["id_pairs_beyond_gate"] == 1  # the 1.5 m pair at 100 000 us is inside it
    wide = client.get(_url(200_000, match_center_m=30)).json()
    assert wide["records"][0]["pair_gate_m"] == 30.0 and wide["id_pairs_beyond_gate"] == 0
    expected = _expected(tmp_path, DisagreementThresholds(match_center_m=30.0))
    assert [entry["record"] for entry in wide["records"]] == _records_at(expected, 200_000)


def test_thresholds_are_the_commands_and_change_the_records(tmp_path: Path) -> None:
    client = _client(tmp_path)
    limits = DisagreementThresholds(center_m=2.0, timing_ms=50.0)
    body = client.get(_url(100_000, center_m=2, timing_ms=50)).json()
    expected = _expected(tmp_path, limits)
    assert body["thresholds"] == limits.to_json()
    assert [entry["record"]["kind"] for entry in body["records"]] == ["class"]
    assert body["counts"] == expected.counts
    assert body["counts"]["timing"] == 0  # 50 ms is not above 50 ms
    assert [entry["record"] for entry in body["records"]] == _records_at(expected, 100_000)
    for time_us in TIMES_US:
        answer = client.get(_url(time_us, center_m=2, timing_ms=50)).json()
        assert [entry["record"] for entry in answer["records"]] == _records_at(expected, time_us)
    assert client.get(_url(250_000, timing_ms=50)).json()["records"] == []


def _records_at(expected: SceneDisagreement, time_us: int) -> list[dict[str, object]]:
    return [record.to_json() for record in expected.records if record.time_us == time_us]


@pytest.mark.parametrize(
    ("query", "message"),
    [
        ({"center_m": -1}, "center_m is -1.0, which is not a finite number of at least 0"),
        ({"size_m": "nan"}, "size_m is nan, which is not a finite number of at least 0"),
        ({"timing_ms": "inf"}, "timing_ms is inf, which is not a finite number of at least 0"),
        ({"yaw_deg": 181}, "a yaw difference is never above 180 degrees. Give a value from 0"),
    ],
)
def test_a_threshold_the_command_refuses_is_400_with_its_message(
    tmp_path: Path, query: dict[str, object], message: str
) -> None:
    response = _client(tmp_path).get(_url(0, **query))
    assert response.status_code == 400, response.text
    assert message in response.json()["detail"]


def test_a_value_that_is_not_a_number_or_no_time_is_refused(tmp_path: Path) -> None:
    client = _client(tmp_path)
    assert client.get(_url(0, center_m="far")).status_code == 422
    assert client.get(f"/api/scenes/{SCENE}/disagreement").status_code == 422
    assert client.get(f"/api/scenes/{SCENE}/disagreement?time_us=0.5").status_code == 422


def test_a_misspelt_threshold_is_refused_not_left_out(tmp_path: Path) -> None:
    # The command refuses an unknown option; the route must not answer with the default
    # centre_m of 1 m when the caller meant 5 m.
    response = _client(tmp_path).get(_url(0, centre_m=5))
    assert response.status_code == 422, response.text
    assert "centre_m" in response.text


@pytest.mark.parametrize("scene_id", ["a..b", "x.partial", "a%5Cb", "a%00b"])
def test_a_bad_scene_id_is_400_before_any_path_is_read(tmp_path: Path, scene_id: str) -> None:
    response = _client(tmp_path).get(f"/api/scenes/{scene_id}/disagreement?time_us=0")
    assert response.status_code == 400, response.text
    assert response.json()["detail"] == "bad scene id"


def test_a_scene_that_is_not_there_is_404(tmp_path: Path) -> None:
    response = _client(tmp_path).get("/api/scenes/missing/disagreement?time_us=0")
    assert response.status_code == 404
    assert response.json()["detail"] == "scene not found"


def test_a_time_that_is_no_sample_has_no_records(tmp_path: Path) -> None:
    body = _client(tmp_path).get(_url(50_000)).json()
    assert body["records"] == [] and body["sample"] is None and body["records_total"] == 0
    assert len(body["samples"]) == len(TIMES_US)


def test_at_most_1000_records_per_answer_scored_ones_first(tmp_path: Path) -> None:
    scene = disagreement_scene(SCENE)
    # 1,005 more boxes of agent a at 100 000 us, 10 m apart and far from everything else:
    # 1,005 presence records that score 0, beside the two scored records of that sample.
    lone = tuple(
        Annotation(
            "a",
            100_000,
            f"lone-{index}",
            "car",
            (200.0 + 10.0 * index, 50.0, 0.8),
            (4.0, 2.0, 1.6),
            SE3.identity(),
            None,
            BoxFrame.WORLD,
        )
        for index in range(1005)
    )
    annotations = (*scene.annotations, *lone)
    client = _client(
        tmp_path, replace(scene, annotations=annotations, objects=shared_objects(annotations))
    )
    body = client.get(_url(100_000)).json()
    assert len(body["records"]) == VIEW_MAX_RECORDS == 1000
    assert body["records_total"] == 1007 and body["records_omitted"] == 7
    kinds = [entry["record"]["kind"] for entry in body["records"]]
    assert kinds.count("geometry") == 1 and kinds.count("class") == 1
    assert body["sample"]["counts"]["presence_unknown"] == 1005  # counts are never capped
    times = [entry["record"]["time_us"] for entry in body["records"]]
    assert times == [100_000] * 1000


def test_the_analysis_runs_once_per_scene_and_thresholds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[DisagreementThresholds | None] = []
    real = disagreement.scene_disagreement

    def counted(scene: Scene, **options: Any) -> SceneDisagreement:
        calls.append(options.get("thresholds"))
        return real(scene, **options)

    monkeypatch.setattr(disagreement, "scene_disagreement", counted)
    client = _client(tmp_path)
    for time_us in TIMES_US:
        assert client.get(_url(time_us)).status_code == 200
    assert len(calls) == 1
    assert client.get(_url(0, center_m=2)).status_code == 200
    assert len(calls) == 2
    manifest = tmp_path / SCENE / "manifest.json"
    stamp = manifest.stat().st_mtime_ns + 1_000_000_000
    os.utime(manifest, ns=(stamp, stamp))  # the scene was written again: read and analyse it again
    assert client.get(_url(0, center_m=2)).status_code == 200
    assert len(calls) == 3


def test_requests_that_arrive_during_the_first_analysis_wait_for_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Playback asks at every sample and the routes run in a thread pool: a request that
    arrives while the first analysis runs reads its answer, it does not start another."""
    calls: list[DisagreementThresholds | None] = []
    both = threading.Event()
    real = disagreement.scene_disagreement

    def slow(scene: Scene, **options: Any) -> SceneDisagreement:
        calls.append(options.get("thresholds"))
        if len(calls) == 1:
            assert both.wait(20), "the second request never reached the analysis"
            time.sleep(0.2)  # the second request is at the analysis by now
        return real(scene, **options)

    arrived: list[Path | None] = []

    def adapter(directory: Path | None) -> str | None:
        arrived.append(directory)  # called by the route just before the analysis
        if len(arrived) == 2:
            both.set()
        return adapter_name(directory)

    first = _client(tmp_path)
    # Read the scene once first, so both requests below find it in the scene cache.
    assert first.get(f"/api/scenes/{SCENE}/frame?time_us=0").status_code == 200
    second: Any = TestClient(first.app)
    monkeypatch.setattr(disagreement, "scene_disagreement", slow)
    monkeypatch.setattr("coperceive.app.server.adapter_name", adapter)
    clients = (first, second)
    statuses: list[int] = []

    def ask(client: Any, time_us: int) -> None:
        statuses.append(client.get(_url(time_us)).status_code)

    threads = [
        threading.Thread(target=ask, args=(client, time_us))
        for client, time_us in zip(clients, (0, 100_000), strict=True)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert not any(thread.is_alive() for thread in threads)
    assert statuses == [200, 200]
    assert len(calls) == 1


# ---- the scene viewed over SSH, and an opened bundle that reads a local copy ------------


class _FakeStream:
    """The cluster side as the local mirror reads it: a folder of prepared scenes. Every
    call is recorded, so a test can tell that a refused id never reached the cluster."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.calls: list[str] = []

    def ready_scenes(self) -> list[dict[str, object]]:
        self.calls.append("ready_scenes")
        return [
            {"scene_id": path.name, "mtime_ns": (path / "COMPLETE.json").stat().st_mtime_ns}
            for path in sorted(self.root.iterdir())
            if (path / "COMPLETE.json").is_file()
        ]

    def read(self, path: str, offset: int = 0, length: int | None = None, **_: object) -> bytes:
        self.calls.append(f"read {path}")
        source = self.root / path
        if not source.is_file():
            raise StreamRefused(f"{path} is not there", missing=True)
        data = source.read_bytes()[offset:]
        return data if length is None else data[:length]


def _write(scene: Scene, folder: Path, complete: dict[str, object]) -> None:
    write_scene(scene, folder)
    (folder / "COMPLETE.json").write_text(json.dumps(complete) + "\n", encoding="utf-8")


def test_over_ssh_the_route_reads_the_mirror_and_refuses_a_bad_id_before_the_stream(
    tmp_path: Path,
) -> None:
    cluster = tmp_path / "cluster"
    # The cluster copy records an adapter whose observer field the analysis uses.
    _write(disagreement_scene(SCENE), cluster / SCENE, {"adapter": "griffin"})
    stream = _FakeStream(cluster)
    cache = DiskCache(tmp_path / "disk-cache", 1024**2)
    fake: Any = stream
    remote = RemoteScenes(fake, tmp_path / "mirror", cache)
    client: Any = TestClient(create_app(root=tmp_path / "mirror", token=None, remote=remote))
    for scene_id in ("a..b", "x.partial", "a%5Cb", "a%00b"):
        response = client.get(f"/api/scenes/{scene_id}/disagreement?time_us=0")
        assert response.status_code == 400, response.text
        assert response.json()["detail"] == "bad scene id"
    assert stream.calls == []  # refused before anything was asked of the cluster
    missing = client.get("/api/scenes/missing/disagreement?time_us=0")
    assert missing.status_code == 404 and missing.json()["detail"] == "scene not found"
    assert client.get(_url(0)).status_code == 200  # the first answer mirrors the scene
    mirrored = read_scene(tmp_path / "mirror" / SCENE, points=False)
    expected = scene_disagreement(mirrored, adapter="griffin")
    assert expected.seen_by["available"] is True  # the observer field changes the records
    for time_us in TIMES_US:
        body = client.get(_url(time_us)).json()
        assert body["seen_by"] == dict(expected.seen_by)
        assert [entry["record"] for entry in body["records"]] == _records_at(expected, time_us)
        assert body["score"] == expected.score
    assert not any(call.endswith("points.bin") for call in stream.calls)


def test_a_bundle_that_reads_a_local_copy_takes_the_copys_adapter_like_the_summary(
    tmp_path: Path,
) -> None:
    served = tmp_path / "bundle" / "scenes"
    _write(disagreement_scene(SCENE), served / SCENE, {})
    library = tmp_path / "library"
    shutil.copytree(served / SCENE, library / SCENE)
    (library / SCENE / "COMPLETE.json").write_text('{"adapter": "griffin"}\n', encoding="utf-8")
    report = {
        "schema": "coperceive-bundle-open",
        "scenes": [
            {"scene_id": SCENE, "sensor_data": "local-copy", "local_copy": str(library / SCENE)}
        ],
        "library_roots": [str(library)],
    }
    info = tmp_path / "bundle" / "open.json"
    info.write_text(json.dumps(report), encoding="utf-8")
    bundle: Any = TestClient(create_app(root=served, token=None, bundle_info=info))
    with bundle as client:  # the context runs the app's shutdown, which removes its jobs folder
        summary = client.get(f"/api/scenes/{SCENE}").json()
        assert summary["bundle"]["sensor_data"] == "local-copy"
        expected = scene_disagreement(read_scene(served / SCENE, points=False), adapter="griffin")
        for time_us in TIMES_US:
            body = client.get(_url(time_us)).json()
            assert body["seen_by"] == summary["seen_by"] == dict(expected.seen_by)
            assert [entry["record"] for entry in body["records"]] == _records_at(expected, time_us)
