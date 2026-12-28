# SPDX-License-Identifier: Apache-2.0
"""The boxes of detections topics in ``coperceive ros2 live``: on its timeline and in its
recordings, both compared with what ``ros2 convert`` writes for the same messages. Synthetic
messages only (``tests/ros2_live_drive.py``); no ROS 2 system.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from coperceive.app.server import create_app
from coperceive.evalview import frame_rows
from coperceive.ros2.config import BridgeConfig, parse_config
from coperceive.ros2.convert import convert, format_report
from coperceive.ros2.live import Limits, LiveSession
from coperceive.ros2.timeline import DETECTOR_WAIT_NS, MAX_STEPS, BoxCounts, LiveTimeline
from coperceive.store import read_scene
from coperceive.viewdata import frame_document, pose_times
from fastapi.testclient import TestClient

from tests.ros2_live_drive import (
    FRAMES,
    MS,
    T0,
    Row,
    after,
    boxes,
    config,
    drive,
    image,
    live_session,
    objects,
    play,
    pose1,
    sweep,
    tree,
)
from tests.ros2_recording import Found, write_bag

TOKEN = "live-secret"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
WRITE = {**AUTH, "X-Coperceive-Request": "1"}
RUN = "ros2-detections"
CAR, RSU = "/car1/boxes", "/rsu1/objects"
GUIDE = Path(__file__).parents[1] / "docs" / "guides" / "ros2-live.md"
BOTH = [config(detector=True, truth=True), config(FRAMES, detector=True, truth=True)]


def _client(session: LiveSession | None, root: Path) -> Any:
    # Any on purpose: without httpx's types the client's methods are unknown to the checker.
    return TestClient(create_app(root=root, token=TOKEN, live=session))


def _us(at_ms: int) -> int:
    return T0 * 1_000_000 + at_ms * 1000


def _found() -> list[Row]:
    """A detector stamped now with a pose of its car, now near a sweep, now with neither, and
    ground truth of the roadside unit on times of its own; one message of each is empty."""
    rows = [boxes(at) for at in (990, 1045, 1110, 1200, 1245, 1290, 1390)]
    rows += [boxes(1500, ()), objects(1003), objects(1103), objects(1260)]
    return [*rows, boxes(1303, (), RSU)]


def _drive() -> list[Row]:
    return sorted(drive() + _found(), key=lambda row: row[2])


class _Reader:
    """A page that follows the timeline: every step as it is first given, and when."""

    def __init__(self, session: LiveSession) -> None:
        self.session = session
        self.now = 0
        self.timeline = LiveTimeline(session, clock=lambda: self.now)
        self.steps: dict[int, dict[str, Any]] = {}
        self.read_at: dict[int, int] = {}
        self._last = 0

    def read(self) -> dict[str, BoxCounts]:
        page = self.timeline.page(self._last, MAX_STEPS)
        self._last = page.last
        for step in page.documents:
            document = cast(dict[str, Any], step)
            self.steps[document["time_us"]] = document
            self.read_at[document["time_us"]] = self.now // 1000
        return page.boxes

    def follow(self, rows: list[Row], *, often: bool = True) -> None:
        for row in sorted(rows, key=lambda row: row[2]):
            self.now = row[2]
            play(self.session, [row])
            if often:
                self.read()


def _drawn(document: dict[str, Any]) -> list[Any]:
    return [*document["boxes"], *document["predictions"]]


# --- the steps ------------------------------------------------------------------------------


@pytest.mark.parametrize("settings", BOTH, ids=["own times", "time.frames"])
@pytest.mark.parametrize("often", [False, True], ids=["read once", "read after every message"])
def test_live_boxes_are_those_ros2_convert_writes(
    tmp_path: Path, settings: BridgeConfig, often: bool
) -> None:
    rows = _drive()
    report = convert(write_bag(tmp_path / "bag", rows), settings, tmp_path / "scenes" / "drive")
    scene = read_scene(tmp_path / "scenes" / "drive")
    reader = _Reader(live_session(settings))
    reader.follow(rows, often=often)
    reader.session.stopped(None)
    counts = reader.read()

    assert list(reader.steps) == list(pose_times(scene))
    predicted = 0
    for time_us, document in reader.steps.items():
        wanted = frame_rows(
            tmp_path / "scenes" / "predictions",
            RUN,
            "drive",
            time_us,
            compare=None,
            scene=lambda: scene,
        )["rows"]
        # A row's number counts the boxes of the step here, and those of the scene there.
        want = [{**row, "row": None} for row in cast(list[dict[str, Any]], wanted)]
        assert [{**row, "row": None} for row in document["predictions"]] == want
        assert document["boxes"] == frame_document(scene, time_us)["boxes"]
        assert (document["boxes_left_out"], document["gone_boxes"]) == (0, 0)
        predicted += len(want)
    # The comparison above compared something: predictions, and ground truth only as such.
    assert (counts[CAR].drawn, counts[RSU].drawn) == (report.predictions, report.ground_truth)
    assert predicted == report.predictions > 0
    assert sum(len(step["boxes"]) for step in reader.steps.values()) == report.ground_truth > 0
    assert {row["status"] for step in reader.steps.values() for row in step["predictions"]} == {
        "unscored"
    }
    for name, came in ((CAR, 14), (RSU, 6)):
        row = counts[name]
        assert (row.came, row.drawn + row.undrawn) == (came, came)
        assert (row.late, row.unplaced) == (0, 0)


def test_a_fixed_agent_stands_at_the_times_of_its_boxes() -> None:
    """The steps of a session that has nothing but the boxes of a roadside unit."""
    session = live_session(_rsu_alone())
    reader = _Reader(session)
    reader.follow([boxes(at, topic=RSU) for at in (1000, 1100)])
    assert list(reader.steps) == [_us(1000), _us(1100)]
    for document in reader.steps.values():
        assert document["agents"][0]["pose"]["tz"] == 6.0
        assert len(document["boxes"]) == 2


def _rsu_alone(*, camera: bool = False) -> BridgeConfig:
    place = {"translation": [0, 0, 6], "rotation_xyzw": [0, 0, 0, 1]}
    topic: dict[str, Any] = {"topic": RSU, "frame": "body", "classes": {"car": "car"}}
    topic |= {"layout": "vision_msgs_4", "ground_truth": True}
    agent: dict[str, Any] = {"id": "rsu1", "type": "infrastructure"}
    agent["pose"] = {"fixed": place, "frame": "world"}
    agent["detections"] = [topic]
    if camera:
        front = {"topic": "/car1/image", "sensor": "front", "frame": "link"}
        agent["cameras"] = [{**front, "body_from_sensor": place}]
    return parse_config({"version": 1, "world_frame": "map", "agents": [agent]})


def test_images_of_a_fixed_agent_leave_the_buffer_only_once_their_step_is_made() -> None:
    """Its pose is written at their times, so they make steps; nobody reads, the buffer holds
    one of them, and the detector is behind."""
    session = live_session(_rsu_alone(camera=True), Limits(images_per_topic=1))
    reader = _Reader(session)
    rows = [boxes(900, topic=RSU), *(image(at) for at in range(1000, 1500, 100))]
    reader.follow(rows, often=False)
    session.stopped(None)
    reader.read()
    assert list(reader.steps) == [_us(at) for at in (900, 1000, 1100, 1200, 1300, 1400)]


def test_the_guides_example_is_a_valid_live_configuration() -> None:
    text = GUIDE.read_text(encoding="utf-8").split("```yaml\n", 1)[1].split("```", 1)[0]
    settings = parse_config(yaml.safe_load(text))
    session = LiveSession(settings)
    for number in (1, 2):
        roles = [topic.role for topic in session.topics.values() if f"/car{number}/" in topic.name]
        assert sorted(roles) == ["camera", "detections", "point cloud", "pose"]
    assert [agent.detections[0].layout for agent in settings.agents] == ["vision_msgs_4"] * 2


def test_the_steps_to_check_a_real_system_are_the_same_in_the_guide_and_the_design_note() -> None:
    """A user finds them in the guide, a reviewer beside what is unverified."""
    note = GUIDE.parents[1] / "design" / "v02-b10-ros2-bridge.md"
    found: list[list[str]] = []
    for path, title in ((GUIDE, "First session"), (note, "Verification on a real ROS 2 system")):
        section = path.read_text(encoding="utf-8").split(f"\n## {title}\n", 1)[1]
        lines = section.split("\n## ", 1)[0].splitlines()
        found.append([line for line in lines if line.split(". ", 1)[0].isdigit()])
    assert found[0] == found[1]
    assert [line.split(". ", 1)[0] for line in found[0]] == [str(n) for n in range(1, 11)]


# --- slow, late and silent detectors ----------------------------------------------------------


def test_steps_wait_for_a_slow_detector() -> None:
    """Boxes that come 300 ms after their stamp are on their steps when those are first read."""
    reader = _Reader(live_session(config(FRAMES, detector=True)))
    reader.follow(drive() + [after(boxes(at), 300) for at in range(600, 1600, 100)])
    reader.session.stopped(None)
    counts = reader.read()
    assert [len(step["predictions"]) for step in reader.steps.values()] == [2] * 6
    # The four messages stamped before the first step are on none.
    assert counts[CAR] == BoxCounts(came=20, drawn=12, undrawn=8)


def test_a_detector_that_is_too_late_holds_no_step_back_for_long_and_is_counted() -> None:
    """Boxes 1.5 s behind: their steps are final after a second's wait, never change again,
    and no box is drawn at another time."""
    reader = _Reader(live_session(config(FRAMES, detector=True)))
    reader.follow(drive(30) + [after(boxes(at), 1500) for at in range(0, 4000, 100)])
    first = {time_us: list(step["predictions"]) for time_us, step in reader.steps.items()}
    waited = [reader.read_at[time_us] - time_us for time_us in reader.steps]
    assert max(waited) <= DETECTOR_WAIT_NS // 1000 + 250_000
    reader.session.stopped(None)
    counts = reader.read()
    # The last step waited for the end of the sweeps, as it does without a detector, so its
    # boxes were still in time.
    assert {t: len(step["predictions"]) for t, step in reader.steps.items()} == {
        _us(at): 2 if at == 3900 else 0 for at in range(1000, 4000, 100)
    }
    assert all(reader.timeline.document(t)["predictions"] == rows for t, rows in first.items())
    assert counts[CAR] == BoxCounts(came=80, drawn=2, undrawn=20, late=58)


@pytest.mark.parametrize(
    "topic", ["/car1/image", "/car2/points"], ids=["a 30 Hz camera", "a 20 Hz LiDAR"]
)
def test_a_fast_sensor_does_not_cut_the_wait_for_a_detector_short(topic: str) -> None:
    """The buffer keeps 20 messages of a sensor, two thirds of a second and one second of these
    two. The boxes come after 450 ms, and a pose may be 500 ms from its step."""
    fast = (
        [image(1000 + number * 100 // 3) for number in range(100)]
        if topic == "/car1/image"
        else [sweep("car2", at) for at in range(1000, 4350, 50)]
    )
    frames = {"topic": "/car1/points", "tolerance_ms": 50, "max_pose_gap_ms": 500}
    reader = _Reader(live_session(config(frames, detector=True)))
    rows = [row for row in drive(34) if row[0] != topic] + fast
    reader.follow(rows + [after(boxes(at), 450) for at in range(600, 4500, 100)])
    reader.session.stopped(None)
    counts = reader.read()
    assert [len(step["predictions"]) for step in reader.steps.values()] == [2] * 34
    # Four messages are stamped before the first step, and one after the last.
    assert counts[CAR] == BoxCounts(came=78, drawn=68, undrawn=10)


def test_a_detector_that_is_behind_moves_no_sweep_to_another_step(tmp_path: Path) -> None:
    """The buffer holds half a second of sweeps, so each step is made before its wait is over,
    while the step before it still keeps the sweeps that are nearer to that one. The roadside
    unit sends every other scan, 67 ms before the step it does not belong to."""
    settings = config({**FRAMES, "tolerance_ms": 70}, detector=True)
    rows = [row for row in drive(20) if row[0] != "/rsu1/points"] + [boxes(900)]
    rows += [sweep("rsu1", at, 1) for at in range(1033, 3000, 200)]
    rows.sort(key=lambda row: row[2])
    convert(write_bag(tmp_path / "bag", rows), settings, tmp_path / "drive")
    scene = read_scene(tmp_path / "drive")
    reader = _Reader(live_session(settings, Limits(sweeps_per_topic=5)))
    reader.follow(rows, often=False)
    reader.session.stopped(None)
    reader.read()
    assert list(reader.steps) == list(pose_times(scene))
    for time_us, document in reader.steps.items():
        wanted = cast(dict[str, Any], frame_document(scene, time_us))["point_sensors"]
        found = {row["agent_id"] for row in document["point_sensors"] + document["gone_sensors"]}
        assert found == {row["agent_id"] for row in wanted}
    assert any(document["gone_sensors"] for document in reader.steps.values())


def test_a_nearer_message_that_comes_after_its_step_is_late_and_convert_uses_it(
    tmp_path: Path,
) -> None:
    """The one way in which a live step can hold other boxes than the recording."""
    settings = config(FRAMES, detector=True)
    rows = [*drive(20), boxes(970, [Found()]), after(boxes(1005), 1400)]
    rows.sort(key=lambda row: row[2])
    report = convert(write_bag(tmp_path / "bag", rows), settings, tmp_path / "scenes" / "drive")
    reader = _Reader(live_session(settings))
    reader.follow(rows)
    counts = reader.read()
    assert counts[CAR] == BoxCounts(came=3, drawn=1, late=2)
    assert len(reader.steps[_us(1000)]["predictions"]) == 1
    step = cast(dict[str, Any], reader.timeline.document(_us(1000)))
    assert step["predictions"] == reader.steps[_us(1000)]["predictions"]
    assert report.predictions == 2


def test_a_detector_that_falls_silent_is_waited_for_a_second_and_then_no_more() -> None:
    reader = _Reader(live_session(config(FRAMES, detector=True)))
    reader.follow([*drive(40), boxes(1000), boxes(1100)])
    waited = {time_us: reader.read_at[time_us] - time_us for time_us in reader.steps}
    assert waited[_us(1000)] < 300_000
    assert max(waited.values()) <= DETECTOR_WAIT_NS // 1000 + 250_000
    # It has been silent for two seconds from 3103 ms on.
    assert max(late for time_us, late in waited.items() if time_us >= _us(3200)) < 300_000
    assert reader.read()[CAR] == BoxCounts(came=4, drawn=4)


# --- limits -----------------------------------------------------------------------------------


def test_a_step_shows_ground_truth_first_and_then_the_highest_scores(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("coperceive.ros2.timeline.MAX_STEP_BOXES", 4)
    scores = (0.3, 0.9, 0.1, 0.8, 0.2)
    found = [Found(results=(("car", score),)) for score in scores]
    reader = _Reader(live_session(config(FRAMES, detector=True, truth=True)))
    reader.follow([*drive(2), objects(1000), boxes(1000, found), boxes(1100, found)])
    reader.session.stopped(None)
    counts = reader.read()
    first, second = reader.steps[_us(1000)], reader.steps[_us(1100)]
    assert (len(first["boxes"]), first["boxes_left_out"]) == (2, 3)
    assert [row["score"] for row in first["predictions"]] == [0.9, 0.8]
    assert [row["score"] for row in second["predictions"]] == [0.9, 0.8, 0.3, 0.2]
    assert second["boxes_left_out"] == 1
    assert counts[CAR] == BoxCounts(came=10, drawn=10)  # on a step, shown or not


def test_the_oldest_steps_lose_their_boxes_and_say_so(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("coperceive.ros2.timeline.MAX_BOXES", 5)
    reader = _Reader(live_session(config(FRAMES, detector=True)))
    reader.follow([*drive(4), *(boxes(at) for at in range(1000, 1400, 100))])
    reader.session.stopped(None)
    reader.read()
    kept = [reader.timeline.document(_us(at)) for at in range(1000, 1400, 100)]
    assert [len(_drawn(cast(dict[str, Any], step))) for step in kept] == [0, 0, 2, 2]
    assert [step["gone_boxes"] for step in kept] == [2, 2, 0, 0]


def test_an_answer_ends_when_it_holds_enough_boxes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("coperceive.ros2.timeline.MAX_PAGE_BOXES", 3)
    session = live_session(config(FRAMES, detector=True))
    play(session, [*drive(4), *(boxes(at) for at in range(1000, 1400, 100))])
    session.stopped(None)
    timeline = LiveTimeline(session)
    pages = [timeline.page(number, MAX_STEPS) for number in (0, 2, 4)]
    assert [(len(page.documents), page.last, page.latest) for page in pages] == [
        (2, 2, 4),
        (2, 4, 4),
        (0, 4, 4),
    ]


def test_boxes_that_leave_the_buffer_before_their_step_are_counted() -> None:
    """The roadside unit has sent nothing, so no step is final, and one message is held."""
    session = live_session(config(FRAMES, detector=True), Limits(detections_per_topic=1))
    timeline = LiveTimeline(session, clock=lambda: T0 * 10**9 + 1300 * MS)
    play(session, [pose1(1000), sweep("car1", 1000), boxes(1000), boxes(1100), boxes(1200)])
    page = timeline.page(0, 10)
    assert page.documents == ()
    assert page.boxes[CAR] == BoxCounts(came=6, unplaced=4)
    assert (page.unplaced, page.waited_for) == (0, ())  # those are sweeps and poses


def test_boxes_leave_the_buffer_only_once_their_step_has_them() -> None:
    """Nobody reads, and the buffer holds one message of the detector."""
    session = live_session(config(FRAMES, detector=True), Limits(detections_per_topic=1))
    reader = _Reader(session)
    rows = [*drive(8), *(after(boxes(at), 250) for at in range(1000, 1800, 100))]
    reader.follow(rows, often=False)
    session.stopped(None)
    counts = reader.read()
    assert [len(step["predictions"]) for step in reader.steps.values()] == [2] * 8
    assert counts[CAR] == BoxCounts(came=16, drawn=16)


# --- over HTTP --------------------------------------------------------------------------------


def test_the_page_is_told_what_came_and_what_is_drawn_per_topic(tmp_path: Path) -> None:
    session = live_session(BOTH[1])
    client = _client(session, tmp_path)
    play(session, _drive())
    session.stopped(None)
    body = client.get("/api/live/steps", headers=AUTH).json()
    empty = {"undrawn": 0, "late": 0, "unplaced": 0}
    assert body["detections"] == [
        {"topic": CAR, "agent_id": "car1", "source": "single", "messages": 8, "boxes": 14}
        | {**empty, "drawn": 10, "undrawn": 4},
        {"topic": RSU, "agent_id": "rsu1", "source": None, "messages": 4, "boxes": 6}
        | {**empty, "drawn": 4, "undrawn": 2},  # the empty message at 1303 ms is nearer
    ]
    assert (body["detector_wait_s"], body["max_step_boxes"], body["max_boxes"]) == (1, 500, 50_000)
    assert not [note for note in body["notes"] if "boxes" in note]
    said = "/car1/image: its images are recorded, and not shown while the session is live."
    assert said in body["notes"]
    where = {"time_us": _us(1200)}
    step = client.get("/api/live/frame", params=where, headers=AUTH).json()
    assert [row["agent_id"] for row in step["predictions"]] == ["car1", "car1"]
    session.refuse(CAR, f"{CAR} has another type.")
    body = client.get("/api/live/steps", headers=AUTH).json()
    assert [row["topic"] for row in body["detections"]] == [RSU]


# --- recording --------------------------------------------------------------------------------


@pytest.fixture
def one_moment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Both runs are written in the same second: run.json holds the time."""

    class Clock(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> Clock:
            return cls(2026, 1, 2, 3, 4, 5, tzinfo=tz)

    monkeypatch.setattr("coperceive.ros2.detections.datetime", Clock)


@pytest.mark.usefixtures("one_moment")
@pytest.mark.parametrize("settings", BOTH, ids=["own times", "time.frames"])
@pytest.mark.parametrize("run_id", [None, "mine"], ids=["the default run", "a named run"])
def test_a_recording_is_the_scene_and_the_run_ros2_convert_writes(
    tmp_path: Path, settings: BridgeConfig, run_id: str | None
) -> None:
    rows, out = _drive(), tmp_path / "out"
    report = convert(write_bag(tmp_path / "bag", rows), settings, out / "run-1", run_id=run_id)
    session = live_session(settings)
    root = tmp_path / "library"
    client = _client(session, root)
    play(session, [pose1(0), boxes(0)])  # before Record: in neither
    body = {"scene_id": "run-1", "run_id": run_id}
    started = client.post("/api/live/recording", json=body, headers=WRITE).json()
    assert (started["state"], started["run_id"]) == ("recording", run_id or RUN)
    assert list(root.iterdir()) == []  # nothing is written while it records
    play(session, rows)
    saved = client.post("/api/live/recording/save", json={}, headers=WRITE).json()

    assert (saved["state"], saved["run_id"]) == ("saved", run_id or RUN)
    assert tree(root / "run-1") == tree(out / "run-1")
    assert tree(root / "predictions") == tree(out / "predictions")
    assert set(tree(root / "predictions")) == {
        f"{run_id or RUN}/run.json",
        f"{run_id or RUN}/run-1/boxes.parquet",
    }
    # The one difference: where the layout of the message is known from.
    said, wanted = (
        [line for line in text.splitlines() if not line.startswith("  layout: ")]
        for text in (saved["summary"], format_report(report))
    )
    assert said == wanted
    assert "  layout: vision_msgs_4 (from the configuration" in saved["summary"]

    # The scene can be opened with its run at once, also when it is the first run there is.
    runs = client.get("/api/scenes/run-1/predictions", headers=AUTH).json()["runs"]
    assert [(run["run_id"], run["evaluated"]) for run in runs] == [(run_id or RUN, False)]
    path = f"/api/scenes/run-1/predictions/{run_id or RUN}/frame"
    frame = client.get(path, params={"time_us": _us(1200)}, headers=AUTH).json()
    # Without time.frames the car has no pose at exactly 1200 ms.
    assert len(frame["rows"]) == (0 if settings.frames is None else 2)
    assert (frame["display_threshold"], frame["score_threshold"]) == (None, None)


def test_a_recording_without_a_detector_writes_no_run(tmp_path: Path) -> None:
    session = live_session(_rsu_alone())
    client = _client(session, tmp_path)
    body = {"scene_id": "run-1", "run_id": "mine"}
    refused = client.post("/api/live/recording", json=body, headers=WRITE)
    assert refused.status_code == 400
    assert "Leave its name out" in refused.json()["detail"]
    client.post("/api/live/recording", json={"scene_id": "run-1"}, headers=WRITE)
    play(session, [boxes(1000, topic=RSU)])
    saved = client.post("/api/live/recording/save", json={}, headers=WRITE).json()
    assert (saved["state"], saved["run_id"]) == ("saved", None)
    assert not (tmp_path / "predictions").exists()
    scene = read_scene(tmp_path / "run-1")
    assert len(scene.annotations) == 2
    assert [pose.time_us for pose in scene.agents[0].poses] == [_us(1000)]


@pytest.mark.parametrize("refused", [False, True], ids=["silent", "refused meanwhile"])
def test_a_detector_that_sent_nothing_leaves_no_run(tmp_path: Path, refused: bool) -> None:
    """The run is planned, since the detector may still send, and then not written: an empty
    one would say that it looked and found nothing."""
    session = live_session(config(FRAMES, detector=True))
    client = _client(session, tmp_path)
    body = {"scene_id": "run-1", "run_id": "mine"}
    started = client.post("/api/live/recording", json=body, headers=WRITE).json()
    assert started["run_id"] == "mine"
    play(session, drive(2))
    if refused:
        session.refuse(CAR, f"{CAR} has another type.")
    saved = client.post("/api/live/recording/save", json={}, headers=WRITE).json()
    assert (saved["state"], saved["run_id"]) == ("saved", None)
    assert "no message was converted, so nothing is written for this topic" in saved["summary"]
    assert [path.name for path in tmp_path.iterdir()] == ["run-1"]


def test_a_refused_detector_plans_no_run_so_no_run_is_in_its_way(tmp_path: Path) -> None:
    """The page shows no field for the name of the run then."""
    session = live_session(config(FRAMES, detector=True))
    client = _client(session, tmp_path)
    other = tmp_path / "predictions" / RUN / "run.json"
    other.parent.mkdir(parents=True)
    other.write_text("{}", encoding="utf-8")  # a run of that name from something else
    body = {"scene_id": "run-1", "run_id": None}
    in_the_way = client.post("/api/live/recording", json=body, headers=WRITE)
    assert in_the_way.status_code == 409
    session.refuse(CAR, f"{CAR} has another type.")
    started = client.post("/api/live/recording", json=body, headers=WRITE)
    assert (started.status_code, started.json()["run_id"]) == (200, None)
    play(session, drive(2))
    saved = client.post("/api/live/recording/save", json={}, headers=WRITE).json()
    assert (saved["state"], saved["run_id"]) == ("saved", None)
    assert tree(tmp_path / "predictions") == {f"{RUN}/run.json": b"{}"}


@pytest.mark.parametrize("name", ["", "../out", "a/b", ".hidden", "x.", "a b", "CON", "é"])
def test_a_recording_refuses_a_run_name_that_is_no_folder_name(tmp_path: Path, name: str) -> None:
    client = _client(live_session(config(detector=True)), tmp_path / "library")
    body = {"scene_id": "run-1", "run_id": name}
    answer = client.post("/api/live/recording", json=body, headers=WRITE)
    assert answer.status_code == 400
    assert "Choose another name for the predictions run" in answer.json()["detail"]
    assert list((tmp_path / "library").iterdir()) == []


def test_a_recording_never_writes_into_a_scene_of_a_run_and_is_kept_when_refused(
    tmp_path: Path,
) -> None:
    session = live_session(config(FRAMES, detector=True))
    client = _client(session, tmp_path)

    def post(action: str, body: dict[str, Any]) -> Any:
        return client.post(f"/api/live/recording{action}", json=body, headers=WRITE)

    held = tmp_path / "predictions" / RUN / "run-1"
    held.mkdir(parents=True)
    taken = post("", {"scene_id": "run-1"})
    assert taken.status_code == 409
    assert "--run" not in taken.json()["detail"]
    assert "Choose another name for the predictions run" in taken.json()["detail"]
    held.rmdir()
    held.parent.rmdir()
    assert post("", {"scene_id": "run-1"}).status_code == 200
    play(session, [*drive(2), boxes(1000)])
    held.mkdir(parents=True)  # someone writes that run meanwhile
    refused = post("/save", {})
    assert refused.status_code == 409
    state = client.get("/api/live/steps", headers=AUTH).json()["recording"]
    assert (state["state"], state["scene_id"], state["run_id"]) == ("unsaved", "run-1", RUN)
    assert not (tmp_path / "run-1").exists()
    assert list(held.iterdir()) == []
    saved = post("/save", {"run_id": "second"})
    assert (saved.status_code, saved.json()["run_id"]) == (200, "second")
    assert (tmp_path / "predictions" / "second" / "run-1" / "boxes.parquet").is_file()


def test_a_scene_that_cannot_be_written_leaves_no_run_and_the_recording_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = live_session(config(FRAMES, detector=True))
    client = _client(session, tmp_path / "library")
    client.post("/api/live/recording", json={"scene_id": "run-1"}, headers=WRITE)
    play(session, [*drive(2), boxes(1000)])

    def full(*_: Any, **__: Any) -> None:
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patched:
        patched.setattr("coperceive.ros2.convert.write_scene", full)
        failed = client.post("/api/live/recording/save", json={}, headers=WRITE)
    assert failed.status_code == 400
    assert "No space left" in failed.json()["detail"]
    assert tree(tmp_path / "library") == {}
    assert session.unsaved == "run-1"
    assert client.post("/api/live/recording/save", json={}, headers=WRITE).status_code == 200
    assert set(tree(tmp_path / "library" / "predictions")) == {
        f"{RUN}/run.json",
        f"{RUN}/run-1/boxes.parquet",
    }


def test_a_recording_stops_taking_in_at_the_box_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("coperceive.ros2.record.MAX_SCENE_BOXES", 3)
    session = live_session(config(FRAMES, detector=True))
    client = _client(session, tmp_path)
    client.post("/api/live/recording", json={"scene_id": "run-1"}, headers=WRITE)
    play(session, [pose1(1000), sweep("car1", 1000), boxes(1000), boxes(1100), image(1100)])
    state = client.get("/api/live/steps", headers=AUTH).json()["recording"]
    assert (state["state"], state["messages"]) == ("unsaved", 3)
    assert "its boxes reached the limit of 3 boxes" in state["problem"]
    saved = client.post("/api/live/recording/save", json={}, headers=WRITE)
    assert (saved.status_code, saved.json()["run_id"]) == (200, RUN)
