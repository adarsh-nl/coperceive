# SPDX-License-Identifier: Apache-2.0
"""The viewer's side of ``coperceive ros2 live``: the time steps of a live session, and its
recording into a new scene, both compared with what ``ros2 convert`` writes for the same
messages. Synthetic messages only (``tests/ros2_live_drive.py``); no ROS 2 system.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from coperceive.app.server import create_app
from coperceive.cli import main
from coperceive.ros2.config import BridgeConfig, parse_config
from coperceive.ros2.convert import convert, format_report
from coperceive.ros2.live import Limits, LiveSession
from coperceive.ros2.timeline import (
    LIVE_SCENE_ID,
    MAX_STEPS,
    WAIT_NS,
    LiveTimeline,
    NotOnTimeline,
    StepPage,
)
from coperceive.store import read_scene
from coperceive.viewdata import frame_document, frame_points, pose_times
from fastapi.testclient import TestClient

from tests.fake_rclpy import FakeRos
from tests.ros2_live_drive import (
    FRAMES,
    MS,
    T0,
    TYPES,
    Row,
    boxes,
    config,
    drive,
    image,
    live_session,
    play,
    pose1,
    pose2,
    sweep,
    tree,
)
from tests.ros2_recording import write_bag

TOKEN = "live-secret"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
WRITE = {**AUTH, "X-Coperceive-Request": "1"}
SECOND_US = 1_000_000


def _client(session: LiveSession | None, root: Path) -> Any:
    # Any on purpose: without httpx's types the client's methods are unknown to the checker.
    return TestClient(create_app(root=root, token=TOKEN, live=session))


def _us(at_ms: int) -> int:
    return T0 * SECOND_US + at_ms * 1000


def _steps(timeline: LiveTimeline) -> list[dict[str, Any]]:
    return [cast(dict[str, Any], step) for step in timeline.page(0, MAX_STEPS).documents]


def _timeline(session: LiveSession, now_ms: int) -> LiveTimeline:
    return LiveTimeline(session, clock=lambda: T0 * 10**9 + now_ms * MS)


@pytest.mark.parametrize("settings", [config(), config(FRAMES)], ids=["own times", "time.frames"])
@pytest.mark.parametrize("often", [False, True], ids=["read once", "read after every message"])
def test_the_steps_are_those_of_the_scene_ros2_convert_writes(
    tmp_path: Path, settings: BridgeConfig, often: bool
) -> None:
    rows = drive()
    convert(write_bag(tmp_path / "bag", rows), settings, tmp_path / "scene")
    scene = read_scene(tmp_path / "scene")
    session = live_session(settings)
    now = [rows[0][2]]
    timeline = LiveTimeline(session, clock=lambda: now[0])
    points: dict[tuple[int, str, str], bytes] = {}
    after = 0
    documents: list[dict[str, Any]] = []
    for index, row in enumerate(rows):
        now[0] = row[2]
        play(session, [row])
        if index == len(rows) - 1:
            session.stopped(None)
        if not often and index < len(rows) - 1:
            continue
        page = timeline.page(after, MAX_STEPS)
        after = page.last
        for step in page.documents:
            document = cast(dict[str, Any], step)
            documents.append(document)
            for sensor in document["point_sensors"]:
                key = (document["time_us"], sensor["agent_id"], sensor["sensor_id"])
                points[key] = timeline.world_points(*key)

    assert [document["time_us"] for document in documents] == list(pose_times(scene))
    posed = {(agent.agent_id, pose.time_us) for agent in scene.agents for pose in agent.poses}
    for document in documents:
        time_us = document["time_us"]
        extra = {"unposed_sensors", "gone_sensors"}
        shown = {key: value for key, value in document.items() if key not in extra}
        assert shown == {**frame_document(scene, time_us), "scene_id": LIVE_SCENE_ID}
        assert document["gone_sensors"] == []
    assert points == {
        (cloud.time_us, cloud.agent_id, cloud.sensor_id): frame_points(
            scene, cloud.time_us, cloud.agent_id, cloud.sensor_id
        )
        for cloud in scene.point_clouds
        if (cloud.agent_id, cloud.time_us) in posed
    }
    assert points  # the comparison above compared something
    last = timeline.page(after, 1)
    assert (last.late, last.ended) == (0, True)
    assert (last.unplaced, last.waited_for) == (0, ())
    assert last.drawn == len(points)


@pytest.mark.parametrize("settings", [config(), config(FRAMES)], ids=["own times", "time.frames"])
def test_a_session_that_nobody_reads_loses_no_step(tmp_path: Path, settings: BridgeConfig) -> None:
    """Two seconds of messages, and the buffer keeps half a second: the steps are made before
    it lets their messages go, and only the points of the older sweeps are gone."""
    rows = drive(20)
    convert(write_bag(tmp_path / "bag", rows), settings, tmp_path / "scene")
    scene = read_scene(tmp_path / "scene")
    session = live_session(settings, Limits(12, 5, 5))
    now = [0]
    timeline = LiveTimeline(session, clock=lambda: now[0])
    for row in rows:
        now[0] = row[2]
        play(session, [row])
    session.stopped(None)
    page = timeline.page(0, MAX_STEPS)

    steps = [cast(dict[str, Any], step) for step in page.documents]
    assert [step["time_us"] for step in steps] == list(pose_times(scene))
    assert (page.late, page.unplaced, page.waited_for) == (0, 0, ())
    drawn = gone = 0
    for step in steps:
        wanted = cast(dict[str, Any], frame_document(scene, step["time_us"]))
        assert step["agents"] == wanted["agents"]
        left = {(row["agent_id"], row["sensor_id"]) for row in step["gone_sensors"]}
        held = {(row["agent_id"], row["sensor_id"]) for row in step["point_sensors"]}
        sweeps = {(row["agent_id"], row["sensor_id"]) for row in wanted["point_sensors"]}
        assert (left | held, left & held) == (sweeps, set())
        drawn, gone = drawn + len(sweeps), gone + len(left)
    assert (page.drawn, page.drawn + page.undrawn) == (drawn, 20 * 3)
    assert gone > 0  # the buffer did let sweeps go


def test_a_step_without_a_pose_says_so_and_nothing_is_guessed() -> None:
    session = live_session(config(FRAMES))
    play(session, drive())
    session.stopped(None)
    timeline = _timeline(session, 0)
    steps = {step["time_us"]: step for step in _steps(timeline)}
    gap = steps[_us(1300)]
    poses = {agent["agent_id"]: agent["pose"] for agent in gap["agents"]}
    assert poses["car1"] is not None
    assert poses["car2"] is None
    assert gap["unposed_sensors"] == [{"agent_id": "car2", "sensor_id": "lidar"}]
    assert "car2" not in {row["agent_id"] for row in gap["point_sensors"]}
    with pytest.raises(NotOnTimeline, match="car2 lidar has no sweep drawn"):
        timeline.world_points(_us(1300), "car2", "lidar")
    assert steps[_us(1100)]["unposed_sensors"] == []
    assert timeline.page(0, 1).undrawn > 0


def test_a_scene_lists_no_sweep_that_cannot_be_placed(tmp_path: Path) -> None:
    """Asking for the points of such a sweep fails, so the viewer could not draw the step."""
    convert(write_bag(tmp_path / "bag", drive()), config(FRAMES), tmp_path / "scene")
    scene = read_scene(tmp_path / "scene")
    assert ("car2", _us(1300)) in {(c.agent_id, c.time_us) for c in scene.point_clouds}
    rows = cast(dict[str, Any], frame_document(scene, _us(1300)))["point_sensors"]
    assert {row["agent_id"] for row in rows} == {"car1", "rsu1"}
    assert all(frame_points(scene, _us(1300), row["agent_id"], "lidar") for row in rows)


def test_a_step_waits_for_every_topic_but_not_for_a_silent_one() -> None:
    session = live_session(config())
    start: list[Row] = [pose1(100), pose2(100)]
    start += [sweep(agent, 100) for agent in ("car1", "car2", "rsu1")]
    play(session, start)
    # The camera has sent nothing, so the step is not final yet: an image may still come.
    assert _steps(_timeline(session, 110)) == []
    timeline = _timeline(session, 110 + WAIT_NS // MS)
    assert [step["time_us"] for step in _steps(timeline)] == [_us(100)]
    play(session, [pose2(50)])  # stamped before the step that is already made
    page = timeline.page(0, 10)
    assert (len(page.documents), page.late, page.ended) == (1, 1, False)


@pytest.mark.parametrize("settings", [None, FRAMES], ids=["own times", "time.frames"])
@pytest.mark.parametrize("sent", [(), (900, 910), (1000, 60_000)], ids=["none", "old", "ahead"])
def test_a_detections_topic_changes_no_step_and_is_not_waited_for(
    settings: dict[str, Any] | None, sent: tuple[int, ...]
) -> None:
    found: list[dict[str, Any]] = []
    for detector in (False, True):
        session = live_session(config(settings, detector=detector))
        timeline = _timeline(session, 1600)
        extra = [boxes(at) for at in sent] if detector else []
        play(session, extra + drive())
        page = timeline.page(0, MAX_STEPS)
        counts = (page.late, page.drawn, page.undrawn, page.unplaced, page.waited_for)
        found.append({"steps": page.documents, "counts": counts})
    assert found[0]["steps"]
    assert found[1] == found[0]


def test_boxes_neither_move_the_timeline_on_nor_make_a_step_when_they_leave() -> None:
    """Every topic is silent, the boxes are stamped far ahead, and the buffer holds one message
    of them: a pose that comes after them is still in time."""

    def read(detector: bool) -> tuple[StepPage, StepPage]:
        session = live_session(config(detector=detector), Limits(detections_per_topic=1))
        timeline = _timeline(session, 110 + WAIT_NS // MS)
        play(session, [pose1(100), sweep("car1", 100)])
        if detector:
            play(session, [boxes(100), boxes(60_000), boxes(60_100)])
        play(session, [pose2(50)])
        first = timeline.page(0, 10)
        play(session, [pose2(200)])
        return first, timeline.page(0, 10)

    pages = read(detector=False)
    assert [(len(page.documents), page.late) for page in pages] == [(2, 0), (3, 0)]
    assert read(detector=True) == pages


def test_a_reader_that_falls_behind_gets_every_step_and_is_told_what_is_gone(
    tmp_path: Path,
) -> None:
    limits = Limits(poses_per_topic=4, sweeps_per_topic=2, images_per_topic=2)
    session = live_session(config(), limits)
    client = _client(session, tmp_path)
    play(session, [pose1(0), sweep("car1", 0)])
    session.stopped(None)
    first = client.get("/api/live/steps", headers=AUTH).json()
    assert (first["last_step"], first["ended"]) == (1, True)
    where = {"time_us": _us(0), "agent_id": "car1", "sensor_id": "lidar"}
    assert client.get("/api/live/points", params=where, headers=AUTH).status_code == 200

    play(session, [row for at in range(100, 1100, 100) for row in (pose1(at), sweep("car1", at))])
    second = client.get("/api/live/steps", params={"after": 1}, headers=AUTH).json()
    # Ten poses and ten sweeps came, and four and two are held.
    times = [step["time_us"] for step in second["frames"]]
    assert times == [_us(at) for at in range(100, 1100, 100)]
    assert [len(step["point_sensors"]) for step in second["frames"]] == [0] * 8 + [1, 1]
    assert [len(step["gone_sensors"]) for step in second["frames"]] == [1] * 8 + [0, 0]
    assert (second["drawn"], second["undrawn"], second["unplaced"], second["late"]) == (11, 0, 0, 0)
    gone = client.get("/api/live/points", params=where, headers=AUTH)
    assert gone.status_code == 410
    assert "has left the live buffer" in gone.json()["detail"]
    again = client.get("/api/live/frame", params={"time_us": _us(0)}, headers=AUTH).json()
    assert again["gone_sensors"] == [{"agent_id": "car1", "sensor_id": "lidar"}]
    assert again["point_sensors"] == []
    unknown = client.get("/api/live/frame", params={"time_us": 5}, headers=AUTH)
    assert unknown.status_code == 410  # older than the oldest step kept
    unknown = client.get("/api/live/frame", params={"time_us": _us(50)}, headers=AUTH)
    assert unknown.status_code == 404


@pytest.mark.parametrize("framed", [False, True], ids=["own times", "time.frames"])
@pytest.mark.parametrize("often", [False, True], ids=["read once", "read after every message"])
def test_sweeps_that_leave_while_a_step_waits_for_a_slow_topic_are_counted(
    framed: bool, often: bool
) -> None:
    """The roadside unit sends one sweep a second beside ten a second, and three are held:
    those that left before their step was final are counted, and the topic is named."""
    session = live_session(config(FRAMES if framed else None), Limits(sweeps_per_topic=3))
    now = [0]
    timeline = LiveTimeline(session, clock=lambda: now[0])
    rows: list[Row] = []
    for at in range(0, 1100, 100):
        rows += [pose1(at), sweep("car1", at), pose2(at), sweep("car2", at), image(at)]
        if at % 1000 == 0:
            rows.append(sweep("rsu1", at))
    for row in rows:
        now[0] = row[2]
        play(session, [row])
        if often:
            timeline.page(0, 1)
    page = timeline.page(0, 1)
    steps = {step["time_us"]: step for step in _steps(timeline)}
    drawn = {at: {row["agent_id"] for row in step["point_sensors"]} for at, step in steps.items()}
    if framed:
        # The step at 1000 ms waits for the tolerance. The sweeps of both cars from 0 to
        # 700 ms are gone, and with car1's the steps themselves.
        assert drawn == {_us(at): {"car1", "car2"} for at in (800, 900)}
        assert page.unplaced == 2 * 8
    else:
        expected: dict[int, set[str]] = {_us(at): set() for at in range(100, 800, 100)}
        expected |= {_us(at): {"car1", "car2"} for at in (800, 900)}
        expected |= {_us(0): {"rsu1"}, _us(1000): {"car1", "car2", "rsu1"}}
        assert drawn == expected
        # The step at 0 ms was made at once; the sweeps from 100 to 700 ms left before theirs.
        assert page.unplaced == 2 * 7
    assert page.waited_for == ("/rsu1/points",)
    assert page.late == 0


def test_without_common_steps_a_session_can_draw_no_sweep_and_counts_them(tmp_path: Path) -> None:
    """Poses and sweeps stamped independently, and no time.frames: the usual robot."""
    session = live_session(config())
    client = _client(session, tmp_path)
    play(session, [row for at in range(0, 500, 100) for row in (pose1(at + 7), sweep("car1", at))])
    session.stopped(None)
    body = client.get("/api/live/steps", headers=AUTH).json()
    assert [step["point_sensors"] for step in body["frames"]] == [[]] * 5
    assert (body["drawn"], body["undrawn"], body["time_frames_topic"]) == (0, 5, None)
    framed = _client(live_session(config(FRAMES)), tmp_path)
    answer = framed.get("/api/live/steps", headers=AUTH).json()
    assert answer["time_frames_topic"] == "/car1/points"


def test_the_timeline_keeps_its_newest_steps(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("coperceive.ros2.timeline.MAX_STEPS", 3)
    session = live_session(config())
    timeline = _timeline(session, 0)
    session.stopped(None)
    for at in range(0, 500, 100):
        play(session, [pose1(at)])
        timeline.page(0, 10)
    page = timeline.page(0, 10)
    assert [cast(dict[str, Any], step)["time_us"] for step in page.documents] == [
        _us(at) for at in (200, 300, 400)
    ]
    assert (page.last, page.latest) == (5, 5)


def test_the_live_scene_routes_follow_the_servers_rules(tmp_path: Path) -> None:
    session = live_session(config(FRAMES))
    client = _client(session, tmp_path / "live")
    assert client.get("/api/health", headers=AUTH).json()["live"] == "ros2"
    summary = client.get("/api/live/scene", headers=AUTH).json()
    assert (summary["scene_id"], summary["times_us"]) == (LIVE_SCENE_ID, [])
    names = [agent["display_name"] for agent in summary["agents"]]
    assert names == ["Vehicle 1", "Vehicle 2", "RSU 1"]
    session.refuse("/car2/pose", "/car2/pose has another type.")
    session.deliver("/car1/odom", b"\x00\x01\x00\x00", 1)
    notes = client.get("/api/live/steps", headers=AUTH).json()["notes"]
    assert notes[0].startswith("/car1/odom: none of 1 messages converted: not decoded")
    assert notes[1] == "/car2/pose has another type."
    for path in ("/api/live/steps", "/api/live/scene"):
        assert client.get(path).status_code == 401
    body = {"scene_id": "run-1"}
    assert client.post("/api/live/recording", json=body).status_code == 401
    assert client.post("/api/live/recording", json=body, headers=AUTH).status_code == 403
    assert session.unsaved is None

    plain = _client(None, tmp_path / "plain")
    assert "live" not in plain.get("/api/health", headers=AUTH).json()
    assert plain.get("/api/live/steps", headers=AUTH).status_code == 404
    refused = plain.post("/api/live/recording", json=body, headers=WRITE)
    assert refused.status_code == 404
    assert "Start one with coperceive ros2 live" in refused.json()["detail"]


@pytest.mark.parametrize("settings", [config(), config(FRAMES)], ids=["own times", "time.frames"])
def test_a_recording_is_the_scene_ros2_convert_writes(
    tmp_path: Path, settings: BridgeConfig
) -> None:
    rows = drive()
    report = convert(write_bag(tmp_path / "bag", rows), settings, tmp_path / "out" / "run-1")
    session = live_session(settings)
    root = tmp_path / "library"
    client = _client(session, root)
    play(session, [pose1(0), sweep("car1", 0)])  # before Record: not in the scene
    started = client.post("/api/live/recording", json={"scene_id": "run-1"}, headers=WRITE)
    assert (started.status_code, started.json()["state"]) == (200, "recording")
    assert list(root.iterdir()) == []  # nothing is written while it records
    play(session, rows)
    state = client.get("/api/live/steps", headers=AUTH).json()["recording"]
    assert (state["state"], state["messages"]) == ("recording", len(rows))
    saved = client.post("/api/live/recording/save", json={}, headers=WRITE).json()
    play(session, [pose1(5000)])  # after the stop: not in the scene

    assert (saved["state"], saved["scene_id"]) == ("saved", "run-1")
    assert saved["summary"] == format_report(report)
    assert tree(root / "run-1") == tree(tmp_path / "out" / "run-1")
    assert client.get("/api/scenes", headers=AUTH).json() == [{"scene_id": "run-1"}]
    assert client.get("/api/scenes/run-1", headers=AUTH).json()["point_sweeps"] == report.sweeps
    assert session.unsaved is None


@pytest.mark.parametrize("settings", [None, FRAMES], ids=["own times", "time.frames"])
@pytest.mark.parametrize("sent", [(), (1000, 1100, 1200)], ids=["no message", "three messages"])
def test_boxes_are_not_recorded_and_the_card_and_the_summary_say_so(
    tmp_path: Path, settings: dict[str, Any] | None, sent: tuple[int, ...]
) -> None:
    """The scene is the one of the same drive without a detector, and nothing is dropped
    without a word."""
    states: list[dict[str, Any]] = []
    for detector in (False, True):
        session = live_session(config(settings, detector=detector))
        client = _client(session, tmp_path / str(detector))
        started = client.post("/api/live/recording", json={"scene_id": "run-1"}, headers=WRITE)
        assert started.status_code == 200
        play(session, drive() + ([boxes(at) for at in sent] if detector else []))
        steps = client.get("/api/live/steps", headers=AUTH).json()
        saved = client.post("/api/live/recording/save", json={}, headers=WRITE).json()
        assert saved["state"] == "saved"
        states.append({"steps": steps, "saved": saved})
    without, with_boxes = states
    said = "/car1/boxes: its boxes are not drawn here and not recorded."
    assert said in with_boxes["steps"]["notes"]
    assert said not in without["steps"]["notes"]

    lines = with_boxes["saved"]["summary"].splitlines()
    name = f"detections /car1/boxes ({TYPES['/car1/boxes']})"
    row = lines.index(f"{name}: read {len(sent)}, converted {len(sent)}, skipped 0")
    assert any(line.startswith("  boxes are not recorded: ") for line in lines[row + 1 :])
    assert "boxes" not in without["saved"]["summary"]

    # Nothing is held for boxes that will not be written, and no file differs.
    for key in ("messages", "held_bytes"):
        assert with_boxes["saved"][key] == without["saved"][key]
    assert tree(tmp_path / "True") == tree(tmp_path / "False")


def test_a_recording_of_boxes_alone_is_refused_and_each_refusal_says_once_why(
    tmp_path: Path,
) -> None:
    place = {"translation": [0, 0, 6], "rotation_xyzw": [0, 0, 0, 1]}
    topic: dict[str, Any] = {"topic": "/car1/boxes", "frame": "body", "classes": {"car": "car"}}
    topic |= {"ground_truth": True, "layout": "vision_msgs_4"}
    agent = {"id": "rsu1", "type": "infrastructure", "pose": {"fixed": place, "frame": "world"}}
    agents = [{**agent, "detections": [topic]}]
    session = live_session(parse_config({"version": 1, "world_frame": "map", "agents": agents}))
    client = _client(session, tmp_path)
    client.post("/api/live/recording", json={"scene_id": "run-1"}, headers=WRITE)
    play(session, [boxes(1000)])
    for _ in range(2):
        refused = client.post("/api/live/recording/save", json={}, headers=WRITE)
        assert refused.status_code == 400
        assert refused.json()["detail"].count("boxes are not recorded: ") == 1
    session.refuse("/car1/boxes", "/car1/boxes has another type.")
    notes = client.get("/api/live/steps", headers=AUTH).json()["notes"]
    assert notes == ["/car1/boxes has another type."]


@pytest.mark.parametrize(
    "name",
    ["", "../out", "a/b", "a\\b", ".hidden", "x.partial", "x.", "a b", "predictions", "CON", "é"],
)
def test_a_recording_refuses_a_name_that_is_no_new_scene_folder(tmp_path: Path, name: str) -> None:
    client = _client(live_session(config()), tmp_path / "library")
    answer = client.post("/api/live/recording", json={"scene_id": name}, headers=WRITE)
    assert answer.status_code == 400
    assert "Choose another name" in answer.json()["detail"]
    assert list((tmp_path / "library").iterdir()) == []


def test_a_recording_never_writes_over_a_scene_and_keeps_what_it_could_not_save(
    tmp_path: Path,
) -> None:
    root = tmp_path / "library"
    (root / "old").mkdir(parents=True)
    (root / "old" / "note.txt").write_text("kept", encoding="utf-8")
    session = live_session(config())
    client = _client(session, root)

    def post(action: str, body: dict[str, Any]) -> Any:
        return client.post(f"/api/live/recording{action}", json=body, headers=WRITE)

    assert post("/save", {}).status_code == 409  # nothing is being recorded
    taken = post("", {"scene_id": "old"})
    assert (taken.status_code, "already holds old" in taken.json()["detail"]) == (409, True)
    assert post("", {"scene_id": "new"}).status_code == 200
    assert post("", {"scene_id": "other"}).status_code == 409  # one at a time
    play(session, drive(2))
    (root / "new").mkdir()  # someone makes the folder meanwhile, empty or not
    refused = post("/save", {})
    assert refused.status_code == 409
    assert "Choose another name" in refused.json()["detail"]
    state = client.get("/api/live/steps", headers=AUTH).json()["recording"]
    assert (state["state"], state["messages"]) == ("unsaved", len(drive(2)))
    assert list((root / "new").iterdir()) == []
    unnamed = post("/save", {"scene_id": ""})  # an empty name is not "the name it had"
    assert (unnamed.status_code, "Choose another name" in unnamed.json()["detail"]) == (400, True)
    state = client.get("/api/live/steps", headers=AUTH).json()["recording"]
    assert (state["state"], state["scene_id"]) == ("unsaved", "new")
    saved = post("/save", {"scene_id": "new-2"})
    assert (saved.status_code, saved.json()["state"]) == (200, "saved")
    assert (root / "new-2" / "COMPLETE.json").is_file()
    assert tree(root / "old") == {"note.txt": b"kept"}

    assert post("", {"scene_id": "empty"}).status_code == 200
    nothing = post("/save", {})  # no message came: a scene without a pose is refused
    assert nothing.status_code == 400
    assert "No pose was converted" in nothing.json()["detail"]
    assert post("/discard", {}).json()["state"] == "idle"
    assert not (root / "empty").exists()


def test_a_recording_stops_taking_in_at_the_scene_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("coperceive.ros2.record.MAX_SCENE_POINT_BYTES", 5 * 16)
    session = live_session(config())
    client = _client(session, tmp_path)
    client.post("/api/live/recording", json={"scene_id": "run-1"}, headers=WRITE)
    play(session, [pose1(0), sweep("car1", 0), pose1(100), sweep("car1", 100), sweep("car1", 200)])
    state = client.get("/api/live/steps", headers=AUTH).json()["recording"]
    assert (state["state"], state["messages"], state["held_bytes"]) == ("unsaved", 4, 64)
    assert "stopped by itself" in state["problem"]
    assert client.post("/api/live/recording/save", json={}, headers=WRITE).status_code == 200
    assert len(read_scene(tmp_path / "run-1").point_clouds) == 2


def test_the_command_says_when_a_recording_was_lost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    FakeRos().install(monkeypatch)
    pose = {"topic": "/car1/odom", "frame": "world"}
    agents = [{"id": "car1", "type": "vehicle", "pose": pose}]
    topics = tmp_path / "topics.yaml"
    text = yaml.safe_dump({"version": 1, "world_frame": "map", "agents": agents})
    topics.write_text(text, encoding="utf-8")

    def serve(**options: Any) -> None:
        client = _client(options["live"], tmp_path)
        client.post("/api/live/recording", json={"scene_id": "run-1"}, headers=WRITE)

    monkeypatch.setattr("coperceive.app.serve.run", serve)
    monkeypatch.delenv("COPERCEIVE_TOKEN", raising=False)
    main(["ros2", "live", "--config", str(topics), "--root", str(tmp_path)])
    assert "The recording run-1 was not saved" in capsys.readouterr().err
    assert not (tmp_path / "run-1").exists()
