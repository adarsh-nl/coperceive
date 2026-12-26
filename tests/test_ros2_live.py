# SPDX-License-Identifier: Apache-2.0
"""``coperceive ros2 live``: the user's rclpy imported lazily, the topics subscribed to in
serialised form, every message converted by the code of ``ros2 convert``, a bounded buffer,
and the ``/api/live`` routes of the app's server.

No ROS 2 installation is used: ``tests/fake_rclpy.py`` stands in for rclpy and publishes
synthetic messages built by ``tests/ros2_recording.py``. These tests show that the live
path and ``ros2 convert`` agree and that the buffer and routes keep their rules; they do
not show that a real rclpy or a real ROS 2 system behaves like the stand-in.
"""

from __future__ import annotations

import math
import os
import struct
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest
import yaml
from coperceive.app.server import create_app
from coperceive.cli import main
from coperceive.ros2.config import BridgeConfig, parse_config
from coperceive.ros2.convert import convert
from coperceive.ros2.live import (
    GRAPH_EVERY_S,
    Limits,
    LiveError,
    LiveSession,
    Provider,
    load_rclpy,
)
from coperceive.se3 import SE3
from coperceive.store import read_scene
from fastapi.testclient import TestClient

from tests.fake_rclpy import SENSOR_DATA, FakeRos
from tests.ros2_recording import (
    IMAGE,
    ODOMETRY,
    POINT_CLOUD2,
    POSE_STAMPED,
    image_writer,
    odometry,
    pose_stamped,
    write_bag,
    xyzi_cloud,
)

S = math.sqrt(0.5)
YAW90 = (0.0, 0.0, S, S)  # ROS order x, y, z, w
T0 = 100  # seconds
MS = 1_000_000  # nanoseconds in a millisecond
TOKEN = "live-secret"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
GRAPH = {
    "/car1/odom": [ODOMETRY],
    "/car1/points": [POINT_CLOUD2],
    "/car1/image": [IMAGE],
    "/rsu1/points": [POINT_CLOUD2],
}
Row = tuple[str, str, int, bytes]


def _config(**time: Any) -> dict[str, Any]:
    mount = {"translation": [0.5, 0.0, 1.8], "rotation_xyzw": [0, 0, 0, 1]}
    data: dict[str, Any] = {
        "version": 1,
        "world_frame": "map",
        "agents": [
            {
                "id": "car1",
                "type": "vehicle",
                "pose": {"topic": "/car1/odom", "frame": "world"},
                "point_clouds": [
                    {
                        "topic": "/car1/points",
                        "sensor": "lidar",
                        "frame": "sensor",
                        "body_from_sensor": mount,
                    }
                ],
                "cameras": [
                    {
                        "topic": "/car1/image",
                        "sensor": "front",
                        "frame": "link",
                        "body_from_sensor": mount,
                    }
                ],
            },
            {
                "id": "rsu1",
                "type": "infrastructure",
                "pose": {
                    "fixed": {"translation": [12.0, -4.0, 6.0], "rotation_xyzw": [0, 0, 0, 1]},
                    "frame": "world",
                },
                "point_clouds": [{"topic": "/rsu1/points", "sensor": "lidar", "frame": "body"}],
            },
        ],
    }
    if time:
        data["time"] = time
    return data


def _image(sec: int, nanosec: int, encoding: str = "bgr8") -> bytes:
    pixels = bytes(range(2 * 3 * 3))  # 3 wide, 2 high, 3 bytes a pixel
    writer = image_writer(sec, nanosec, "camera", pixels, width=3, height=2, encoding=encoding)
    return writer.done()


def _drive() -> list[Row]:
    """Two time steps of one car and one roadside unit, with every kind of message."""
    rows: list[Row] = []
    for step in range(2):
        nanosec = step * 100 * MS
        receive = T0 * 10**9 + nanosec + 5 * MS
        pose = odometry(T0, nanosec, "map", (10.0 + step, 2.0, 0.0), YAW90)
        rows.append(("/car1/odom", ODOMETRY, receive, pose))
        points = ((1.0, 2.0, 3.0, 0.5), (4.0, 5.0 + step, 6.0, 0.25))
        cloud = xyzi_cloud(T0, nanosec, "lidar", points)
        rows.append(("/car1/points", POINT_CLOUD2, receive, cloud))
        rows.append(("/car1/image", IMAGE, receive, _image(T0, nanosec)))
        rsu = ((-1.0, -2.0, -3.0, 1.0),)
        rows.append(("/rsu1/points", POINT_CLOUD2, receive, xyzi_cloud(T0, nanosec, "rsu", rsu)))
    return rows


def _ros(monkeypatch: pytest.MonkeyPatch, **settings: Any) -> FakeRos:
    ros = FakeRos(graph=dict(GRAPH), **settings)
    ros.install(monkeypatch)
    return ros


def _started(
    ros: FakeRos, config: BridgeConfig, limits: Limits | None = None, clock: int = 7
) -> tuple[LiveSession, Provider]:
    session = LiveSession(config, limits)
    provider = Provider(load_rclpy(), session, clock=lambda: clock)
    provider.start()
    provider.step(now=0.0)  # asks the graph, subscribes, waits once
    return session, provider


def _drain(ros: FakeRos, provider: Provider) -> None:
    while ros.queue:
        provider.step(now=0.5)  # less than GRAPH_EVERY_S later: no second look at the graph


def _publish(ros: FakeRos, provider: Provider, rows: list[Row]) -> None:
    for topic, _, _, data in rows:
        ros.publish(topic, data)
    _drain(ros, provider)


def _client(
    session: LiveSession | None,
    root: Path,
    *,
    token: str | None = TOKEN,
    base_url: str = "http://testserver",
    **options: Any,
) -> Any:
    # Any on purpose: without httpx's types in the environment the client's methods are
    # unknown to the type checker, and the tests below only read status, headers and bodies.
    app = create_app(root=root, token=token, live=session, **options)
    return TestClient(app, base_url=base_url)


def test_live_items_are_what_ros2_convert_writes_for_the_same_messages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = _drive()
    config = parse_config(_config())
    convert(write_bag(tmp_path / "bag", rows), config, tmp_path / "scene")
    scene = read_scene(tmp_path / "scene")
    ros = _ros(monkeypatch)
    session, provider = _started(ros, config)
    _publish(ros, provider, rows)

    page = session.buffer.page(0, 100)
    assert (page.latest_seq, page.missed, len(page.items)) == (8, 0, 8)
    poses = {i.data.time_us: i.data.pose for i in page.items if i.data.pose is not None}
    assert poses == {pose.time_us: pose.world_from_body for pose in scene.agent("car1").poses}
    sweeps = {
        (i.agent_id, i.sensor_id, i.data.time_us): i.data.sweep
        for i in page.items
        if i.data.sweep is not None
    }
    assert sweeps == {
        (cloud.agent_id, cloud.sensor_id, cloud.time_us): (cloud.xyz_i_f32, cloud.count)
        for cloud in scene.point_clouds
    }
    pictures = {i.data.time_us: i.data.picture for i in page.items if i.data.picture}
    for image in scene.images:
        png = (tmp_path / "scene" / image.path).read_bytes()
        assert pictures[image.time_us] == (png, 3, 2)
    assert {(s.topic, s.msg_type.__name__, s.qos, s.raw) for s in ros.subscriptions} == {
        ("/car1/odom", "Odometry", SENSOR_DATA, True),
        ("/car1/points", "PointCloud2", SENSOR_DATA, True),
        ("/car1/image", "Image", SENSOR_DATA, True),
        ("/rsu1/points", "PointCloud2", SENSOR_DATA, True),
    }
    states = {state.name: state for state in session.topic_states()}
    assert {name: (s.read, s.converted, s.state) for name, s in states.items()} == {
        name: (2, 2, "subscribed") for name in GRAPH
    }
    assert states["/car1/odom"].frame_ids == ("map",)


def test_live_skips_and_counts_with_the_reasons_of_ros2_convert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    good = _drive()
    receive = (T0 + 1) * 10**9
    bad: list[Row] = [
        ("/car1/odom", ODOMETRY, receive, odometry(T0 + 1, 0, "odom", (0.0, 0.0, 0.0))),
        ("/car1/odom", ODOMETRY, receive + 1, odometry(T0 + 2, 0, "map", (0.0,) * 3, (0.0,) * 4)),
        ("/car1/points", POINT_CLOUD2, receive, b"\x00\x01\x00\x00\x01"),
        ("/car1/image", IMAGE, receive, _image(T0 + 1, 0, encoding="bayer_rggb8")),
        ("/rsu1/points", POINT_CLOUD2, receive, xyzi_cloud(0, 0, "rsu", ((math.nan, 0, 0, 1),))),
    ]
    config = parse_config(_config())
    report = convert(write_bag(tmp_path / "bag", good + bad), config, tmp_path / "scene")
    ros = _ros(monkeypatch)
    session, provider = _started(ros, config)
    _publish(ros, provider, good + bad)

    for state in session.topic_states():
        row = report.topics[state.name]
        assert (state.read, state.converted, state.skipped, state.notes) == (
            row.read,
            row.converted,
            row.skipped,
            row.notes,
        )
        assert set(state.frame_ids) == row.frame_ids
    assert report.topics["/car1/odom"].skipped == {
        "frame_id is not the world_frame of the configuration": 1,
        "orientation is not a unit quaternion": 1,
    }
    assert sum(report.topics["/rsu1/points"].notes.values()) == 2  # a zero stamp, a NaN point


def test_live_waits_for_a_topic_and_refuses_one_it_cannot_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ros = _ros(monkeypatch, missing_classes=("Image",))
    ros.graph = {
        "/car1/odom": [POSE_STAMPED, ODOMETRY],
        "/car1/points": ["sensor_msgs/msg/LaserScan"],
        "/car1/image": [IMAGE],
    }
    session, provider = _started(ros, parse_config(_config()))
    states = {state.name: state for state in session.topic_states()}
    assert {name: state.state for name, state in states.items()} == {
        "/car1/odom": "refused",
        "/car1/points": "refused",
        "/car1/image": "refused",
        "/rsu1/points": "waiting",
    }
    assert "published with several types" in str(states["/car1/odom"].problem)
    assert "'sensor_msgs/msg/LaserScan'" in str(states["/car1/points"].problem)
    assert "a point cloud is sensor_msgs/msg/PointCloud2" in str(states["/car1/points"].problem)
    assert "cannot be imported from your ROS 2 installation" in str(states["/car1/image"].problem)
    assert ros.subscriptions == []

    ros.graph["/rsu1/points"] = [POINT_CLOUD2]
    provider.step(now=0.5)  # the graph is not asked again before GRAPH_EVERY_S
    assert ros.subscriptions == []
    provider.step(now=GRAPH_EVERY_S)
    assert [s.topic for s in ros.subscriptions] == ["/rsu1/points"]
    ros.publish("/car1/odom", pose_stamped(T0, 0, "map", (1.0, 2.0, 3.0)))  # refused: not read
    _drain(ros, provider)
    assert session.buffer.state().latest_seq == 0


def test_live_refuses_a_topic_when_rclpy_has_no_raw_subscriptions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ros = _ros(monkeypatch, raw_supported=False)
    session, _ = _started(ros, parse_config(_config()))
    for state in session.topic_states():
        assert state.state == "refused"
        assert "create_subscription takes raw=True" in str(state.problem)


def test_live_counts_a_message_object_and_uses_its_own_clock_for_receive_times(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ros = _ros(monkeypatch)
    config = parse_config(_config(stamp="receive"))
    session, provider = _started(ros, config, clock=5_000_000_123_456)
    ros.publish("/rsu1/points", object())  # what an rclpy without raw=True would pass
    ros.publish("/rsu1/points", xyzi_cloud(T0, 0, "rsu", ((1.0, 2.0, 3.0, 0.5),)))
    _drain(ros, provider)
    (state,) = [s for s in session.topic_states() if s.name == "/rsu1/points"]
    assert state.skipped == {
        "the ROS 2 client passed a message object, not its serialised bytes": 1
    }
    (item,) = session.buffer.page(0, 10).items
    assert (item.data.time_us, item.receive_ns) == (5_000_000_123, 5_000_000_123_456)


def test_live_buffer_keeps_the_newest_items_per_topic_and_says_what_a_reader_missed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ros = _ros(monkeypatch)
    limits = Limits(poses_per_topic=3, sweeps_per_topic=2, images_per_topic=2)
    session, provider = _started(ros, parse_config(_config()), limits)
    for step in range(5):
        ros.publish("/car1/odom", odometry(T0, step * MS, "map", (float(step), 0.0, 0.0)))
    _drain(ros, provider)

    page = session.buffer.page(0, 100)
    assert [item.seq for item in page.items] == [3, 4, 5]
    assert (page.latest_seq, page.oldest_seq, page.missed) == (5, 3, 2)
    assert session.buffer.page(3, 1).items[0].seq == 4
    assert session.buffer.page(3, 100).missed == 0
    (odom,) = [s for s in session.topic_states() if s.name == "/car1/odom"]
    assert (odom.converted, odom.evicted) == (5, 2)

    client = _client(session, tmp_path / "root")
    answer = client.get("/api/live/items", params={"after": 1}, headers=AUTH)
    assert answer.status_code == 200
    body = answer.json()
    assert [item["seq"] for item in body["items"]] == [3, 4, 5]
    assert (body["latest_seq"], body["oldest_seq"], body["missed"]) == (5, 3, 1)
    assert body["items"][0]["pose"]["tx"] == 2.0
    assert body["items"][0]["kind"] == "pose"
    gone = client.get("/api/live/items/1/points", headers=AUTH)
    assert gone.status_code == 410
    assert "left the live buffer" in gone.json()["detail"]
    wrong = client.get("/api/live/items/3/points", headers=AUTH)
    assert (wrong.status_code, wrong.json()["detail"]) == (
        404,
        "Live item 3 is a pose, not a sweep.",
    )
    assert client.get("/api/live/items/6/image", headers=AUTH).status_code == 404
    assert client.get("/api/live/items", params={"limit": 1001}, headers=AUTH).status_code == 422


def test_live_buffer_lets_the_oldest_sweeps_and_images_go_past_its_byte_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ros = _ros(monkeypatch)
    one = 16 * 2  # bytes of one car sweep (two points); the roadside sweep has one point
    limits = Limits(max_bytes=3 * one - 1)
    session, provider = _started(ros, parse_config(_config()), limits)
    for step in range(3):
        points = ((1.0, 2.0, 3.0, 0.5), (4.0, 5.0, 6.0, float(step)))
        ros.publish("/car1/points", xyzi_cloud(T0, step * MS, "lidar", points))
        ros.publish("/rsu1/points", xyzi_cloud(T0, step * MS, "rsu", ((1.0, 1.0, 1.0, 1.0),)))
    _drain(ros, provider)

    state = session.buffer.state()
    assert state.held_bytes <= limits.max_bytes
    held = [(item.topic, item.data.time_us) for item in session.buffer.page(0, 100).items]
    assert held == [
        ("/rsu1/points", T0 * 10**6 + 1000),
        ("/car1/points", T0 * 10**6 + 2000),
        ("/rsu1/points", T0 * 10**6 + 2000),
    ]
    evicted = {s.name: s.evicted for s in session.topic_states() if s.role == "point cloud"}
    assert evicted == {"/car1/points": 2, "/rsu1/points": 1}
    assert state.held_bytes == one + 16 + 16


def test_live_buffer_lets_an_empty_sweep_go_like_any_other_sweep(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ros = _ros(monkeypatch)
    one = 16 * 2  # bytes of one sweep of two points; an empty sweep has none
    limits = Limits(sweeps_per_topic=3, max_bytes=one + 8)  # one sweep of two points fits
    session, provider = _started(ros, parse_config(_config()), limits)
    two = ((1.0, 2.0, 3.0, 0.5), (4.0, 5.0, 6.0, 0.25))
    clouds = [(), two, two, two, (), (), two]  # seq 1 to 7; seq 1, 5 and 6 are empty
    for step, points in enumerate(clouds):
        ros.publish("/car1/points", xyzi_cloud(T0, step * MS, "lidar", points))
        ros.publish("/car1/odom", odometry(T0, step * MS, "map", (float(step), 0.0, 0.0)))
    _drain(ros, provider)

    page = session.buffer.page(0, 100)
    sweeps = [(item.data.time_us, item.size) for item in page.items if item.kind == "points"]
    assert sweeps == [(T0 * 10**6 + 4000, 0), (T0 * 10**6 + 5000, 0), (T0 * 10**6 + 6000, one)]
    assert len([item for item in page.items if item.kind == "pose"]) == 7
    state = session.buffer.state()
    assert (state.held_items, state.held_bytes, state.latest_seq) == (10, one, 14)
    assert state.oldest_seq == page.items[0].seq == 2  # the first pose; the empty sweep left
    assert page.missed == 4
    (cloud_topic,) = [s for s in session.topic_states() if s.name == "/car1/points"]
    assert (cloud_topic.converted, cloud_topic.evicted) == (7, 4)
    assert session.provider_state == "running"


def test_live_skips_a_message_larger_than_the_whole_buffer(monkeypatch: pytest.MonkeyPatch) -> None:
    ros = _ros(monkeypatch)
    session, provider = _started(ros, parse_config(_config()), Limits(max_bytes=16))
    ros.publish("/car1/points", xyzi_cloud(T0, 0, "lidar", ((1.0, 2.0, 3.0, 0.5),) * 2))
    _drain(ros, provider)
    (state,) = [s for s in session.topic_states() if s.name == "/car1/points"]
    assert (state.read, state.converted) == (1, 0)
    assert state.skipped == {"larger than the live buffer (16 bytes)": 1}


def test_live_routes_serve_the_status_points_and_image(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = _drive()
    ros = _ros(monkeypatch)
    frames = {"topic": "/car1/points", "tolerance_ms": 50, "max_pose_gap_ms": 200}
    config = parse_config(_config(frames=frames))
    session, provider = _started(ros, config)
    _publish(ros, provider, rows)
    client = _client(session, tmp_path / "root")

    status = client.get("/api/live/status", headers=AUTH).json()
    assert (status["world_frame"], status["stamp"], status["provider"]) == (
        "map",
        "header",
        "running",
    )
    assert status["time_frames_topic"] == "/car1/points"
    assert status["agents"][1] == {
        "agent_id": "rsu1",
        "type": "infrastructure",
        "fixed_pose": {
            "qw": 1.0,
            "qx": 0.0,
            "qy": 0.0,
            "qz": 0.0,
            "tx": 12.0,
            "ty": -4.0,
            "tz": 6.0,
        },
    }
    camera = [s for s in status["sensors"] if s["sensor_id"] == "front"][0]
    assert camera["modality"] == "camera"
    assert abs(camera["body_from_sensor"]["qw"]) == pytest.approx(0.5)  # link <- optical
    assert [t["state"] for t in status["topics"]] == ["subscribed"] * 4
    assert status["buffer"]["latest_seq"] == 8
    assert status["buffer"]["held_bytes"] == sum(i.size for i in session.buffer.page(0, 99).items)

    items = client.get("/api/live/items", headers=AUTH).json()["items"]
    assert [item["time_us"] for item in items[:4]] == [T0 * 10**6] * 4  # own times, not moved
    sweep = [item for item in items if item["topic"] == "/car1/points"][0]
    assert (sweep["kind"], sweep["points"], sweep["bytes"], sweep["sensor_id"]) == (
        "points",
        2,
        32,
        "lidar",
    )
    blob = client.get(f"/api/live/items/{sweep['seq']}/points", headers=AUTH)
    assert blob.headers["content-type"] == "application/octet-stream"
    assert struct.unpack("<8f", blob.content) == (1.0, 2.0, 3.0, 0.5, 4.0, 5.0, 6.0, 0.25)
    picture = [item for item in items if item["kind"] == "image"][0]
    assert (picture["width"], picture["height"], picture["points"]) == (3, 2, None)
    png = client.get(f"/api/live/items/{picture['seq']}/image", headers=AUTH)
    assert png.headers["content-type"] == "image/png"
    assert png.content.startswith(b"\x89PNG\r\n\x1a\n")


def test_live_routes_follow_the_servers_token_and_host_rules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ros = _ros(monkeypatch)
    session, _ = _started(ros, parse_config(_config()))
    client = _client(session, tmp_path / "root")
    assert client.get("/api/live/status").status_code == 401
    other = {"Authorization": "Bearer other"}
    assert client.get("/api/live/items", headers=other).status_code == 401
    assert client.get("/api/live/status", headers=AUTH).status_code == 200

    anonymous = _client(
        session,
        tmp_path / "open",
        token=None,
        base_url="http://127.0.0.1:8731",
        loopback_port=8731,
    )
    assert anonymous.get("/api/live/status").status_code == 200
    foreign = anonymous.get("/api/live/status", headers={"host": "live.example.org:8731"})
    assert foreign.status_code == 400


def test_live_routes_answer_404_on_a_server_without_a_session(tmp_path: Path) -> None:
    client = _client(None, tmp_path / "root")
    for path in ("/api/live/status", "/api/live/items", "/api/live/items/1/points"):
        answer = client.get(path, headers=AUTH)
        assert answer.status_code == 404
        assert "Start one with coperceive ros2 live" in answer.json()["detail"]
    api = create_app(root=tmp_path / "other", token=None).openapi()
    assert {"/api/live/status", "/api/live/items", "/api/live/items/{seq}/points"} <= set(
        api["paths"]
    )


def test_live_provider_stops_its_session_when_rclpy_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    ros = _ros(monkeypatch)
    session, provider = _started(ros, parse_config(_config()))
    ros.spin_error = RuntimeError("the context is shut down")
    provider.run()  # returns at the error instead of raising it
    assert session.provider_state == "stopped"
    assert session.provider_problem == (
        "the ROS 2 client stopped: RuntimeError: the context is shut down"
    )
    provider.stop()
    provider.stop()
    assert ros.calls.count("destroy_node") == ros.calls.count("shutdown") == 1


def test_live_stop_shuts_a_busy_client_down_before_it_destroys_the_node(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("coperceive.ros2.live.STOP_WAIT_S", 0.05)  # the thread is busy longer
    monkeypatch.setattr("coperceive.ros2.live.SHUTDOWN_WAIT_S", 10.0)  # then ends at once
    ros = _ros(monkeypatch)
    session, provider = _started(ros, parse_config(_config()))
    ros.hold = threading.Event()  # the next spin_once stays busy until rclpy is shut down
    provider.start_thread()
    assert ros.spinning.wait(5.0)
    provider.stop()
    assert ros.calls[-2:] == ["shutdown", "destroy_node"]
    assert (session.provider_state, session.provider_problem) == ("stopped", None)


def test_live_stop_leaves_the_node_of_a_thread_that_does_not_return(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("coperceive.ros2.live.STOP_WAIT_S", 0.05)
    monkeypatch.setattr("coperceive.ros2.live.SHUTDOWN_WAIT_S", 0.05)
    ros = _ros(monkeypatch, shutdown_releases=False)
    session, provider = _started(ros, parse_config(_config()))
    hold = ros.hold = threading.Event()
    provider.start_thread()
    assert ros.spinning.wait(5.0)
    provider.stop()
    assert ros.calls[-1] == "shutdown"
    assert "destroy_node" not in ros.calls  # never destroyed under a thread that still runs
    assert session.provider_state == "stopped"
    hold.set()  # the client returns at last; a second stop only waits for the thread
    monkeypatch.setattr("coperceive.ros2.live.STOP_WAIT_S", 10.0)
    provider.stop()
    assert ros.calls.count("shutdown") == 1
    assert "destroy_node" not in ros.calls


def test_live_start_reports_an_rclpy_that_does_not_start(monkeypatch: pytest.MonkeyPatch) -> None:
    _ros(monkeypatch, init_error=RuntimeError("no middleware"))
    session = LiveSession(parse_config(_config()))
    with pytest.raises(LiveError, match=r"rclpy did not start \(RuntimeError: no middleware\)"):
        Provider(load_rclpy(), session).start()
    assert session.provider_state == "starting"


def _write_config(tmp_path: Path, data: dict[str, Any]) -> Path:
    path = tmp_path / "topics.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    (tmp_path / "library").mkdir()
    return path


def _no_server(**_: Any) -> None:
    raise AssertionError("the server must not start")


def test_ros2_live_without_rclpy_says_what_to_do_and_starts_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setitem(sys.modules, "rclpy", None)  # import rclpy then raises ImportError
    monkeypatch.setattr("coperceive.app.serve.run", _no_server)
    config = _write_config(tmp_path, _config())
    with pytest.raises(SystemExit) as stop:
        main(["ros2", "live", "--config", str(config), "--root", str(tmp_path / "library")])
    assert stop.value.code == 1
    message = capsys.readouterr().err
    assert "uses the ROS 2 Python client (rclpy) of your own ROS 2 installation" in message
    assert "ModuleNotFoundError: import of rclpy halted" in message
    assert "setup file of your ROS 2 installation is sourced" in message
    assert "Nothing is installed for you" in message
    assert "coperceive ros2 convert" in message


def test_ros2_live_refuses_a_bad_configuration_before_importing_rclpy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Without rclpy, a command that imported it before its own checks would stop at the
    # import instead, with the message of the test above.
    monkeypatch.setitem(sys.modules, "rclpy", None)
    monkeypatch.setattr("coperceive.app.serve.run", _no_server)
    config = _write_config(tmp_path, {**_config(), "colour": "red"})
    with pytest.raises(SystemExit) as stop:
        main(["ros2", "live", "--config", str(config), "--root", str(tmp_path / "library")])
    assert stop.value.code == 1
    message = capsys.readouterr().err
    assert "unknown key 'colour'" in message
    assert "cannot import it" not in message
    with pytest.raises(SystemExit) as stop:
        main(["ros2", "live", "--config", str(config), "--root", str(tmp_path / "none")])
    assert stop.value.code == 1  # the configuration is checked first
    assert "unknown key 'colour'" in capsys.readouterr().err
    config.write_text(yaml.safe_dump(_config()), encoding="utf-8")
    with pytest.raises(SystemExit) as stop:
        main(["ros2", "live", "--config", str(config), "--root", str(tmp_path / "none")])
    assert stop.value.code == 2
    message = capsys.readouterr().err
    assert "is not a folder" in message
    assert "cannot import it" not in message
    args = ["ros2", "live", "--config", str(config), "--root", str(tmp_path / "library")]
    with pytest.raises(SystemExit) as stop:
        main([*args, "--port-file", str(tmp_path / "missing" / "port.txt")])
    assert stop.value.code == 2
    message = capsys.readouterr().err
    assert "its folder does not exist" in message
    assert "cannot import it" not in message


def test_ros2_live_serves_on_loopback_with_the_servers_token_rules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ros = _ros(monkeypatch)
    seen: dict[str, Any] = {}

    def serve(**options: Any) -> None:
        seen.update(options)
        session: LiveSession = options["live"]
        assert session.provider_state == "running"
        ros.publish("/rsu1/points", xyzi_cloud(T0, 0, "rsu", ((1.0, 2.0, 3.0, 0.5),)))
        assert ros.delivered.wait(5.0)  # the provider's own thread delivered it
        seen["latest"] = session.buffer.state().latest_seq

    monkeypatch.setattr("coperceive.app.serve.run", serve)
    monkeypatch.setenv("COPERCEIVE_TOKEN", TOKEN)
    config = _write_config(tmp_path, _config())
    port_file = tmp_path / "port.txt"
    main(
        [
            "ros2",
            "live",
            "--config",
            str(config),
            "--root",
            str(tmp_path / "library"),
            "--port",
            "0",
            "--port-file",
            str(port_file),
        ]
    )
    assert (seen["host"], seen["port"], seen["token"], seen["port_file"]) == (
        "127.0.0.1",
        0,
        TOKEN,
        str(port_file),
    )
    assert seen["latest"] == 1
    assert seen["live"].provider_state == "stopped"
    assert ros.calls == ["init", "create_node coperceive_live", "destroy_node", "shutdown"]


def test_nothing_of_coperceive_imports_rclpy_until_ros2_live_runs(tmp_path: Path) -> None:
    # A stand-in rclpy that every import of rclpy finds first. Without one, an import of a
    # missing rclpy fails and leaves nothing in sys.modules, so the check would prove nothing.
    stand_in = tmp_path / "stand-in"
    (stand_in / "rclpy").mkdir(parents=True)
    (stand_in / "rclpy" / "__init__.py").write_text("STAND_IN = True\n", encoding="utf-8")
    code = "\n".join(
        [
            "import sys",
            "import coperceive.app.serve, coperceive.ros2.commands, coperceive.ros2.convert",
            "from coperceive.app.server import create_app",
            "from coperceive.cli import build_parser",
            "from coperceive.ros2.live import load_rclpy",
            "build_parser()",
            f"create_app(root={str(tmp_path / 'root')!r}, token=None)",
            "if 'rclpy' in sys.modules:",
            "    sys.exit(3)",
            "loaded = load_rclpy()",  # the positive control: the stand-in is found
            "sys.exit(0 if getattr(loaded, 'STAND_IN', False) and 'rclpy' in sys.modules else 4)",
        ]
    )
    extra = os.environ.get("PYTHONPATH")
    paths = [str(stand_in), *([extra] if extra else [])]
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": os.pathsep.join(paths)}
    done = subprocess.run(
        [sys.executable, "-c", code],
        cwd=tmp_path,
        env=env,
        check=False,
        capture_output=True,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr


def test_live_session_places_every_configured_sensor() -> None:
    session = LiveSession(parse_config(_config()))
    mounts = {(m.agent_id, m.sensor_id): m.body_from_sensor for m in session.sensors}
    assert mounts[("rsu1", "lidar")] == SE3.identity()
    assert mounts[("car1", "lidar")] == SE3(1.0, 0.0, 0.0, 0.0, 0.5, 0.0, 1.8)
    assert list(session.topics) == ["/car1/odom", "/car1/points", "/car1/image", "/rsu1/points"]
