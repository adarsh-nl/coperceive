# SPDX-License-Identifier: Apache-2.0
"""``coperceive ros2 live``: the configured topics of a running ROS 2 system, on loopback.

The user's own ROS 2 Python client (``rclpy``) is imported by :func:`load_rclpy` when the
command runs, and only in its process: nothing of ROS is a dependency of this package, and
nothing is installed. Each configured topic is subscribed to in its serialised form, and
every message is converted by :func:`coperceive.ros2.convert.convert_message`, the one
conversion ``coperceive ros2 convert`` uses. What is converted waits in a bounded buffer
(:class:`LiveBuffer`) that the app's server hands out on its ``/api/live`` routes
(``coperceive/app/live_routes.py``). Rules and limits: ``docs/guides/ros2-recordings.md``
and ``docs/design/v02-b10-ros2-bridge.md``.
"""

from __future__ import annotations

import importlib
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from typing import Any

from coperceive.model import Modality
from coperceive.ros2.bag import MAX_MESSAGE_BYTES
from coperceive.ros2.config import BridgeConfig
from coperceive.ros2.convert import (
    CLOUD_TYPES,
    DETECTION_TYPES,
    IMAGE_TYPES,
    POSE_TYPES,
    Converted,
    TopicReport,
    Unconvertible,
    convert_message,
    merge_counts,
)
from coperceive.ros2.detections import LAYOUT_ADVICE
from coperceive.se3 import SE3

NODE_NAME = "coperceive_live"
GRAPH_EVERY_S = 1.0  # how often the ROS graph is asked for the topics not yet subscribed
SPIN_TIMEOUT_S = 0.1  # the longest one wait for a message lasts, so that a stop is seen
STOP_WAIT_S = 5 * SPIN_TIMEOUT_S + GRAPH_EVERY_S  # how long a stop waits for the thread
SHUTDOWN_WAIT_S = 2.0  # how long it then waits once rclpy is shut down under a busy thread
ROLE_TYPES: dict[str, tuple[str, ...]] = {
    "pose": POSE_TYPES,
    "point cloud": CLOUD_TYPES,
    "camera": IMAGE_TYPES,
    "detections": DETECTION_TYPES,
}
BOX_BYTES = 1024  # what one converted box counts for in the buffer: about its size in memory
_NOT_BYTES = "the ROS 2 client passed a message object, not its serialised bytes"


class LiveError(ValueError):
    """The live session cannot start. The message says what the user can do."""


@dataclass(frozen=True)
class Limits:
    """How much the buffer holds: items per topic by role, and bytes of all but the poses."""

    poses_per_topic: int = 2000
    sweeps_per_topic: int = 20
    images_per_topic: int = 20
    max_bytes: int = 512 * 1024**2
    detections_per_topic: int = 200

    def per_topic(self, role: str) -> int:
        if role == "pose":
            return self.poses_per_topic
        if role == "detections":
            return self.detections_per_topic
        return self.sweeps_per_topic if role == "point cloud" else self.images_per_topic


@dataclass
class LiveTopic:
    """One configured topic: whose it is, what the ROS graph says of it, what was converted."""

    name: str
    role: str  # pose, point cloud, camera or detections, as in the summary of ros2 convert
    agent_id: str
    sensor_id: str | None  # None for a pose or detections topic
    report: TopicReport  # its type stays "" until the ROS graph names one
    state: str = "waiting"  # waiting, subscribed or refused
    problem: str | None = None
    evicted: int = 0  # converted items that left the buffer


@dataclass(frozen=True)
class LiveItem:
    """One converted message in the buffer, numbered in the order it was converted."""

    seq: int
    topic: str
    agent_id: str
    sensor_id: str | None
    receive_ns: int  # this machine's clock when the ROS 2 client passed the message on
    data: Converted

    @property
    def kind(self) -> str:
        if self.data.pose is not None:
            return "pose"
        if self.data.boxes is not None:
            return "boxes"
        return "points" if self.data.sweep is not None else "image"

    @property
    def size(self) -> int:
        return data_bytes(self.data)


def data_bytes(data: Converted) -> int:
    """Bytes of a converted sweep or PNG file, and about those of boxes; 0 for a pose."""
    if data.boxes is not None:
        return BOX_BYTES * len(data.boxes)
    if data.sweep is not None:
        return len(data.sweep[0])
    return 0 if data.picture is None else len(data.picture[0])


@dataclass(frozen=True)
class Page:
    """The items after a sequence number, and how many of those already left the buffer."""

    items: tuple[LiveItem, ...]
    latest_seq: int  # the number of the newest item converted so far (0: none yet)
    oldest_seq: int | None  # of the oldest item still held
    missed: int


@dataclass(frozen=True)
class BufferState:
    held_items: int
    held_bytes: int
    latest_seq: int
    oldest_seq: int | None
    limits: Limits


class LiveBuffer:
    """The newest converted items, bounded in number per topic and in bytes over all topics.

    Every item gets the next sequence number, from 1. When a topic holds its maximum
    (:class:`Limits`), its oldest item leaves; when the sweeps and images together pass
    ``max_bytes``, the oldest of them leave, whatever their topic (an empty sweep, with
    no point kept, among them). Nothing waits for a reader: a reader that falls behind
    finds that the items it did not fetch in time are gone, and :meth:`page` says how many.
    """

    def __init__(self, limits: Limits) -> None:
        self.limits = limits
        self._lock = threading.Lock()
        self._held: dict[int, LiveItem] = {}  # by seq, in seq order
        self._by_topic: dict[str, deque[int]] = {}  # the held seqs of each topic, oldest first
        # The held sweeps and images of every topic, oldest first, an empty sweep (no point
        # kept, 0 bytes) included: the byte limit lets them go in this order.
        self._sweeps_and_images: deque[int] = deque()
        self._bytes = 0
        self._latest = 0

    def add(
        self,
        topic: LiveTopic,
        receive_ns: int,
        data: Converted,
        leaving: Callable[[list[LiveItem]], None] | None = None,
    ) -> list[str]:
        """Hold one item; returns the topic of every item that left the buffer for it.
        ``leaving`` is called with those items while the buffer still holds them, and
        without its lock, so it may read the buffer. One thread adds."""
        with self._lock:
            self._latest += 1
            item = LiveItem(
                self._latest, topic.name, topic.agent_id, topic.sensor_id, receive_ns, data
            )
            self._held[item.seq] = item
            mine = self._by_topic.setdefault(topic.name, deque())
            mine.append(item.seq)
            if item.kind != "pose":
                self._sweeps_and_images.append(item.seq)
                self._bytes += item.size
            left: list[LiveItem] = []
            excess = self._bytes - self.limits.max_bytes
            while len(mine) > self.limits.per_topic(topic.role):
                old = self._held[mine.popleft()]
                if old.kind != "pose":
                    self._sweeps_and_images.remove(old.seq)  # at most the held ones
                left.append(old)
                excess -= old.size
            while excess > 0:
                old = self._held[self._sweeps_and_images.popleft()]
                self._by_topic[old.topic].remove(old.seq)  # that same item
                left.append(old)
                excess -= old.size
        if left and leaving is not None:
            leaving(left)
        with self._lock:
            for old in left:
                del self._held[old.seq]
                self._bytes -= old.size
        return [old.topic for old in left]

    def item(self, seq: int) -> LiveItem | None:
        with self._lock:
            return self._held.get(seq)

    def page(self, after: int, limit: int) -> Page:
        """At most ``limit`` items with a number above ``after``, oldest first. ``missed``
        counts the items above ``after`` that left the buffer before this call."""
        with self._lock:
            newer: list[LiveItem] = []
            for item in reversed(self._held.values()):  # a reader that keeps up wants few
                if item.seq <= after:
                    break
                newer.append(item)
            newer.reverse()
            missed = max(0, self._latest - max(after, 0) - len(newer))
            oldest = next(iter(self._held), None)
            return Page(tuple(newer[:limit]), self._latest, oldest, missed)

    def state(self) -> BufferState:
        with self._lock:
            oldest = next(iter(self._held), None)
            return BufferState(len(self._held), self._bytes, self._latest, oldest, self.limits)


@dataclass(frozen=True)
class TopicState:
    """A copy of one topic's state and counts, safe to read while messages arrive."""

    name: str
    role: str
    agent_id: str
    sensor_id: str | None
    state: str
    type: str | None
    problem: str | None
    read: int
    converted: int
    skipped: dict[str, int]
    notes: dict[str, int]
    frame_ids: tuple[str, ...]
    evicted: int
    unmapped: tuple[str, ...]  # class ids of boxes left out


@dataclass(frozen=True)
class SensorMount:
    agent_id: str
    sensor_id: str
    modality: Modality
    body_from_sensor: SE3  # for a camera: body <- its optical frame


class LiveSession:
    """The configured topics, their counts and the buffer of one live session."""

    def __init__(self, config: BridgeConfig, limits: Limits | None = None) -> None:
        self.config = config
        self.limits = Limits() if limits is None else limits
        self.buffer = LiveBuffer(self.limits)
        self.topics: dict[str, LiveTopic] = {}
        self.provider_state = "starting"  # starting, running or stopped
        self.provider_problem: str | None = None
        # Told of every message once it is counted: its topic, what it counted, and the
        # item (None when it was skipped). A recording (coperceive/ros2/record.py) listens.
        self.listener: Callable[[str, TopicReport, Converted | None], None] | None = None
        # Shown the items that are about to leave the buffer, which still holds them: the
        # timeline (coperceive/ros2/timeline.py) makes the steps they belong to first.
        self.leaving: Callable[[list[LiveItem]], None] | None = None
        self.unsaved: str | None = None  # the scene id of a recording not written yet
        self._lock = threading.Lock()  # the topics' counts, written by the provider's thread
        mounts: list[SensorMount] = []
        for agent in config.agents:
            if isinstance(agent.pose, str):
                self._topic(agent.pose, "pose", agent.agent_id, None)
            kinds = (
                ("point cloud", Modality.LIDAR, agent.point_clouds),
                ("camera", Modality.CAMERA, agent.cameras),
            )
            for role, modality, entries in kinds:
                for entry in entries:
                    self._topic(entry.topic, role, agent.agent_id, entry.sensor_id)
                    mount = entry.body_from_sensor
                    mounts.append(SensorMount(agent.agent_id, entry.sensor_id, modality, mount))
            for box_topic in agent.detections:
                self._topic(box_topic.topic, "detections", agent.agent_id, None)
        self.sensors = tuple(mounts)

    def _topic(self, name: str, role: str, agent_id: str, sensor_id: str | None) -> None:
        self.topics[name] = LiveTopic(name, role, agent_id, sensor_id, TopicReport(name, "", role))

    def offer(self, name: str, types: list[str]) -> str | None:
        """The ROS graph lists ``name`` with ``types``: the type to subscribe with, or None
        when the topic is refused (its problem then says why and what to do)."""
        topic = self.topics[name]
        accepted = ROLE_TYPES[topic.role]
        with self._lock:
            entry = self.config.detection_topic(name)
            needs = "detections are" if entry is not None else f"a {topic.role} is"
            if len(types) != 1:
                listed = ", ".join(ascii(kind[:80]) for kind in sorted(types)[:8])
                topic.problem = (
                    f"{name} is published with several types ({listed}). Publish it with one "
                    f"type: {needs} {' or '.join(accepted)}."
                )
            elif types[0] not in accepted:
                topic.problem = (
                    f"{name} has type {ascii(types[0][:80])}: {needs} "
                    f"{' or '.join(accepted)}. Correct the topic in the configuration."
                )
            elif entry is not None and entry.layout is None:
                topic.problem = (
                    f"{name}: a live message does not carry the definition of its type, whose "
                    f"layout differs between versions of vision_msgs. {LAYOUT_ADVICE}"
                )
            else:
                return types[0]
            topic.state = "refused"
            return None

    def subscribed(self, name: str, type_name: str) -> None:
        with self._lock:
            topic = self.topics[name]
            topic.report.type = type_name
            topic.state = "subscribed"

    def refuse(self, name: str, problem: str) -> None:
        with self._lock:
            self.topics[name].state = "refused"
            self.topics[name].problem = problem

    def deliver(self, name: str, data: object, receive_ns: int) -> None:
        """One message of topic ``name`` as the ROS 2 client passed it on: converted with
        the conversion of ``ros2 convert``, counted, and held in the buffer."""
        topic = self.topics.get(name)
        if topic is None or topic.state != "subscribed":
            return
        scratch = TopicReport(name, topic.report.type, topic.role)  # converted outside the lock
        item: Converted | None = None
        try:
            if not isinstance(data, bytes | bytearray):
                raise Unconvertible(_NOT_BYTES)
            raw = bytes(data)
            if len(raw) > MAX_MESSAGE_BYTES:
                raise Unconvertible(f"larger than {MAX_MESSAGE_BYTES} bytes")
            converted = convert_message(scratch, raw, receive_ns, self.config)
            if data_bytes(converted) > self.limits.max_bytes:
                raise Unconvertible(f"larger than the live buffer ({self.limits.max_bytes} bytes)")
            item = converted
        except Unconvertible as exc:
            scratch.skipped[str(exc)] = 1
        with self._lock:
            topic.report.read += 1
            if item is not None:
                topic.report.converted += 1
            merge_counts(topic.report, scratch)
        listener = self.listener
        if listener is not None:
            listener(name, scratch, item)
        if item is None:
            return
        left = self.buffer.add(topic, receive_ns, item, self.leaving)
        with self._lock:
            for gone in left:
                self.topics[gone].evicted += 1

    def running(self) -> None:
        with self._lock:
            self.provider_state = "running"

    def stopped(self, problem: str | None) -> None:
        with self._lock:
            self.provider_state = "stopped"
            self.provider_problem = problem

    def topic_states(self) -> list[TopicState]:
        with self._lock:
            return [
                TopicState(
                    topic.name,
                    topic.role,
                    topic.agent_id,
                    topic.sensor_id,
                    topic.state,
                    topic.report.type or None,
                    topic.problem,
                    topic.report.read,
                    topic.report.converted,
                    dict(topic.report.skipped),
                    dict(topic.report.notes),
                    tuple(sorted(topic.report.frame_ids)),
                    topic.evicted,
                    tuple(sorted(topic.report.unmapped)),
                )
                for topic in self.topics.values()
            ]


def load_rclpy() -> Any:
    """The user's own ``rclpy`` module, or a :class:`LiveError` that says what to do."""
    try:
        return importlib.import_module("rclpy")
    except Exception as exc:  # ImportError, or a broken installation (a library not found)
        python = f"{sys.version_info.major}.{sys.version_info.minor}"
        raise LiveError(
            "coperceive ros2 live uses the ROS 2 Python client (rclpy) of your own ROS 2 "
            f"installation, and this Python ({python}, {sys.executable}) cannot import it: "
            f"{type(exc).__name__}: {exc}. Start the command in a shell where the setup file "
            "of your ROS 2 installation is sourced, with a Python of the version that "
            "installation was built for. Nothing is installed for you. To convert a recording "
            "without ROS 2, use coperceive ros2 convert."
        ) from None


def message_class(type_name: str) -> Any:
    """The message class of a type name such as ``sensor_msgs/msg/PointCloud2``, from the
    user's ROS 2 installation (module ``sensor_msgs.msg``, class ``PointCloud2``)."""
    package, kind, name = type_name.split("/")
    return getattr(importlib.import_module(f"{package}.{kind}"), name)


class Provider:
    """Subscribes to the session's topics through ``rclpy`` and spins it in one thread.

    A topic is subscribed to once the ROS graph lists it with a type its role reads; until
    then it waits. Messages arrive in their serialised form (``raw=True``) and go to
    :meth:`LiveSession.deliver`. The quality of service is rclpy's sensor-data profile,
    which (from memory, unverified) keeps only the newest few messages that this thread has
    not taken yet.
    """

    def __init__(
        self, rclpy: Any, session: LiveSession, clock: Callable[[], int] = time.time_ns
    ) -> None:
        self._rclpy = rclpy
        self._session = session
        self._clock = clock
        self._node: Any = None
        self._qos: Any = None
        self._asked = -GRAPH_EVERY_S
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._closed = False  # the node and rclpy were ended (or left to the process's end)

    def start(self) -> None:
        """Start rclpy and its node. Nothing is subscribed to before :meth:`step`."""
        try:
            self._qos = importlib.import_module("rclpy.qos").qos_profile_sensor_data
            self._rclpy.init()
            self._node = self._rclpy.create_node(NODE_NAME)
        except Exception as exc:  # whatever the user's rclpy raises
            with suppress(Exception):  # undo an init that worked; there may be none to undo
                self._rclpy.shutdown()
            raise LiveError(
                f"rclpy did not start ({type(exc).__name__}: {exc}). Check that "
                "the ROS 2 installation works in this shell, for example with ros2 topic "
                "list, then start the command again."
            ) from None
        self._session.running()

    def discover(self) -> None:
        """Subscribe to every waiting topic that the ROS graph now lists."""
        listed: dict[str, list[str]] = {}
        for name, types in self._node.get_topic_names_and_types():
            listed[str(name)] = [str(kind) for kind in types]
        for topic in list(self._session.topics.values()):
            if topic.state != "waiting" or topic.name not in listed:
                continue
            type_name = self._session.offer(topic.name, listed[topic.name])
            if type_name is not None:
                self._subscribe(topic.name, type_name)

    def _subscribe(self, name: str, type_name: str) -> None:
        try:
            kind = message_class(type_name)
        except Exception as exc:  # ImportError or AttributeError from the user's packages
            self._session.refuse(
                name,
                f"the message type {type_name} cannot be imported from your ROS 2 "
                f"installation ({type(exc).__name__}: {exc}). Source the setup file of the "
                "installation that defines it, then start the command again.",
            )
            return
        session, clock = self._session, self._clock

        def received(data: object) -> None:
            session.deliver(name, data, clock())

        try:
            self._node.create_subscription(kind, name, received, self._qos, raw=True)
        except Exception as exc:  # a TypeError when this rclpy has no raw subscriptions
            self._session.refuse(
                name,
                f"rclpy could not subscribe to {name} in serialised form ({type(exc).__name__}: "
                f"{exc}). The live bridge needs an rclpy whose create_subscription takes "
                "raw=True.",
            )
            return
        self._session.subscribed(name, type_name)

    def step(self, now: float | None = None) -> None:
        """Ask the ROS graph for new topics when it is time, then wait for one message."""
        moment = time.monotonic() if now is None else now
        if moment - self._asked >= GRAPH_EVERY_S:
            self._asked = moment
            self.discover()
        self._rclpy.spin_once(self._node, timeout_sec=SPIN_TIMEOUT_S)

    def run(self) -> None:
        """Steps until :meth:`stop`; an error of rclpy ends the session's provider."""
        try:
            while not self._stop.is_set():
                self.step()
        except Exception as exc:  # rclpy shut down by a signal, or a defect of the client
            if self._stop.is_set():  # the error of a client that stop() shut down: no problem
                self._session.stopped(None)
                return
            self._session.stopped(f"the ROS 2 client stopped: {type(exc).__name__}: {exc}")
            return
        self._session.stopped(None)

    def start_thread(self) -> None:
        self._thread = threading.Thread(target=self.run, name="ros2-live", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """End the thread, the node and rclpy. Safe to call more than once.

        The node is destroyed only once the thread has let go of it. A thread still busy
        after ``STOP_WAIT_S`` (in a graph query, or converting a large image) is asked to
        return by shutting rclpy down first; a thread that still has not returned after
        ``SHUTDOWN_WAIT_S`` keeps its node, which then ends with the process instead of
        being destroyed under it.
        """
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=STOP_WAIT_S)
        if self._node is not None and not self._closed:
            self._closed = True
            # rclpy may already be shut down by its own signal handler, so every call below
            # may raise: there is then nothing left to end.
            if thread is not None and thread.is_alive():
                with suppress(Exception):
                    self._rclpy.shutdown()
                thread.join(timeout=SHUTDOWN_WAIT_S)
                if not thread.is_alive():
                    with suppress(Exception):
                        self._node.destroy_node()
            else:
                with suppress(Exception):
                    self._node.destroy_node()
                with suppress(Exception):
                    self._rclpy.shutdown()
        if self._session.provider_state != "stopped":
            self._session.stopped(None)
