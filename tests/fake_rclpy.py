# SPDX-License-Identifier: Apache-2.0
"""A small stand-in for ``rclpy`` and three ROS 2 message packages (tests/test_ros2_live.py).

It is not ROS and talks to nothing. It imitates only the calls ``coperceive.ros2.live``
makes: ``rclpy.init``, ``rclpy.create_node``, ``Node.get_topic_names_and_types``,
``Node.create_subscription(..., raw=True)``, ``rclpy.spin_once``, ``Node.destroy_node``,
``rclpy.shutdown`` and ``rclpy.qos.qos_profile_sensor_data``, written from memory of
rclpy's public interface; that the real rclpy has them with these arguments is unverified.
A test scripts the ROS graph and publishes serialised messages built by
``tests/ros2_recording.py``; each :func:`spin_once` hands one of them to its subscribers.
"""

from __future__ import annotations

import sys
import threading
import time
import types
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

import pytest

SENSOR_DATA = object()  # what rclpy.qos.qos_profile_sensor_data is in the stand-in
MESSAGE_TYPES = {
    "geometry_msgs": ("PoseStamped",),
    "nav_msgs": ("Odometry",),
    "sensor_msgs": ("PointCloud2", "Image"),
    "vision_msgs": ("Detection3DArray",),
}


@dataclass
class Subscription:
    msg_type: type
    topic: str
    callback: Callable[[object], None]
    qos: object
    raw: bool


@dataclass
class FakeRos:
    """The scripted ROS 2 system: its graph, the messages waiting, and what was called."""

    graph: dict[str, list[str]] = field(default_factory=dict[str, list[str]])
    queue: deque[tuple[str, object]] = field(default_factory=deque[tuple[str, object]])
    subscriptions: list[Subscription] = field(default_factory=list[Subscription])
    calls: list[str] = field(default_factory=list[str])
    delivered: threading.Event = field(default_factory=threading.Event)  # a message was handed on
    raw_supported: bool = True
    missing_classes: tuple[str, ...] = ()  # class names the message packages do not define
    spin_error: Exception | None = None
    init_error: Exception | None = None
    # A busy client: spin_once waits until ``hold`` is set (by the test, or by shutdown
    # when ``shutdown_releases``), then raises as a client that was shut down meanwhile.
    hold: threading.Event | None = None
    shutdown_releases: bool = True
    spinning: threading.Event = field(default_factory=threading.Event)  # spin_once is waiting

    def publish(self, topic: str, data: object) -> None:
        self.queue.append((topic, data))

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Put the stand-in modules in ``sys.modules`` for the rest of the test."""
        qos = types.ModuleType("rclpy.qos")
        vars(qos).update(qos_profile_sensor_data=SENSOR_DATA)
        rclpy = types.ModuleType("rclpy")
        vars(rclpy).update(
            init=self._init,
            create_node=self._create_node,
            spin_once=self._spin_once,
            shutdown=self._shutdown,
            qos=qos,
        )
        monkeypatch.setitem(sys.modules, "rclpy", rclpy)
        monkeypatch.setitem(sys.modules, "rclpy.qos", qos)
        for package, names in MESSAGE_TYPES.items():
            msg = types.ModuleType(f"{package}.msg")
            classes = {name: type(name, (), {}) for name in names}
            vars(msg).update(
                {name: kind for name, kind in classes.items() if name not in self.missing_classes}
            )
            top = types.ModuleType(package)
            vars(top).update(msg=msg)
            monkeypatch.setitem(sys.modules, package, top)
            monkeypatch.setitem(sys.modules, f"{package}.msg", msg)

    def _init(self) -> None:
        if self.init_error is not None:
            raise self.init_error
        self.calls.append("init")

    def _create_node(self, name: str) -> FakeNode:
        self.calls.append(f"create_node {name}")
        return FakeNode(self)

    def _spin_once(self, node: FakeNode, *, timeout_sec: float) -> None:
        if self.spin_error is not None:
            raise self.spin_error
        if self.hold is not None:
            self.spinning.set()
            self.hold.wait(10.0)
            if "shutdown" in self.calls:
                raise RuntimeError("the context is shut down")
            return
        if not self.queue:
            time.sleep(min(timeout_sec, 0.01))
            return
        topic, data = self.queue.popleft()
        for subscription in self.subscriptions:
            if subscription.topic == topic:
                subscription.callback(data)
                self.delivered.set()

    def _shutdown(self) -> None:
        self.calls.append("shutdown")
        if self.hold is not None and self.shutdown_releases:
            self.hold.set()


@dataclass
class FakeNode:
    ros: FakeRos

    def get_topic_names_and_types(self) -> list[tuple[str, list[str]]]:
        return [(name, list(kinds)) for name, kinds in self.ros.graph.items()]

    def create_subscription(
        self,
        msg_type: type,
        topic: str,
        callback: Callable[[object], None],
        qos_profile: object,
        *,
        raw: bool = False,
    ) -> Subscription:
        if not self.ros.raw_supported:
            raise TypeError("create_subscription() got an unexpected keyword argument 'raw'")
        subscription = Subscription(msg_type, topic, callback, qos_profile, raw)
        self.ros.subscriptions.append(subscription)
        return subscription

    def destroy_node(self) -> None:
        self.ros.calls.append("destroy_node")
