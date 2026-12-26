# SPDX-License-Identifier: Apache-2.0
"""The ``/api/live`` routes: what a ``coperceive ros2 live`` session converted, read only.

They are added to every app by :func:`coperceive.app.server.create_app` and answer 404
unless the server was started by ``coperceive ros2 live`` (``app.state.live``), so the
app's own guard (token, Host and CSRF rules) covers them like every other ``/api`` route.
Nothing here imports ROS: the session (:mod:`coperceive.ros2.live`) holds converted items.
"""

from __future__ import annotations

from typing import Annotated, Literal, cast

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel

from coperceive.ros2.live import LiveItem, LiveSession
from coperceive.se3 import SE3

MAX_PAGE = 1000  # items in one answer of /api/live/items
_NO_SESSION = (
    "There is no live ROS 2 session on this server. Start one with coperceive ros2 live, "
    "which serves these routes on its own address."
)


class LivePose(BaseModel):
    """A rigid transform as the scene format stores it: unit quaternion, metres."""

    qw: float
    qx: float
    qy: float
    qz: float
    tx: float
    ty: float
    tz: float


class LiveAgent(BaseModel):
    agent_id: str
    type: str
    fixed_pose: LivePose | None  # world <- body of an agent that never moves


class LiveSensor(BaseModel):
    agent_id: str
    sensor_id: str
    modality: Literal["lidar", "camera"]
    body_from_sensor: LivePose  # for a camera: body <- its optical frame


class LiveTopicState(BaseModel):
    """One configured topic: waiting for a publisher, subscribed, or refused (``problem``)."""

    topic: str
    role: Literal["pose", "point cloud", "camera"]
    agent_id: str
    sensor_id: str | None
    state: Literal["waiting", "subscribed", "refused"]
    type: str | None
    problem: str | None
    read: int
    converted: int
    skipped: dict[str, int]
    notes: dict[str, int]
    frame_ids: list[str]
    evicted: int  # converted items that left the buffer


class LiveBufferState(BaseModel):
    held_items: int
    held_bytes: int
    latest_seq: int
    oldest_seq: int | None
    poses_per_topic: int
    sweeps_per_topic: int
    images_per_topic: int
    max_bytes: int


class LiveStatus(BaseModel):
    world_frame: str
    stamp: Literal["header", "header_or_receive", "receive"]
    time_frames_topic: str | None  # in the configuration; live items keep their own times
    provider: Literal["starting", "running", "stopped"]
    provider_problem: str | None
    agents: list[LiveAgent]
    sensors: list[LiveSensor]
    topics: list[LiveTopicState]
    buffer: LiveBufferState


class LiveItemOut(BaseModel):
    """One converted message. A sweep's points and an image's PNG are fetched by ``seq``."""

    seq: int
    topic: str
    agent_id: str
    sensor_id: str | None
    kind: Literal["pose", "points", "image"]
    time_us: int
    receive_ns: int
    pose: LivePose | None  # world <- body, for kind pose
    points: int | None
    width: int | None
    height: int | None
    bytes: int


class LiveItems(BaseModel):
    """Items above ``after``, oldest first; ``missed`` of those left the buffer unread."""

    items: list[LiveItemOut]
    latest_seq: int
    oldest_seq: int | None
    missed: int


def _pose(value: SE3) -> LivePose:
    return LivePose(
        qw=value.qw, qx=value.qx, qy=value.qy, qz=value.qz, tx=value.tx, ty=value.ty, tz=value.tz
    )


def _item(item: LiveItem) -> LiveItemOut:
    data = item.data
    return LiveItemOut(
        seq=item.seq,
        topic=item.topic,
        agent_id=item.agent_id,
        sensor_id=item.sensor_id,
        kind=cast(Literal["pose", "points", "image"], item.kind),
        time_us=data.time_us,
        receive_ns=item.receive_ns,
        pose=None if data.pose is None else _pose(data.pose),
        points=None if data.sweep is None else data.sweep[1],
        width=None if data.picture is None else data.picture[1],
        height=None if data.picture is None else data.picture[2],
        bytes=item.size,
    )


def _session(app: FastAPI) -> LiveSession:
    session = getattr(app.state, "live", None)
    if session is None:
        raise HTTPException(status_code=404, detail=_NO_SESSION)
    return cast(LiveSession, session)


def _held(session: LiveSession, seq: int, kind: str) -> LiveItem:
    item = session.buffer.item(seq)
    if item is None:
        if 0 < seq <= session.buffer.state().latest_seq:
            raise HTTPException(
                status_code=410,
                detail=f"Item {seq} has left the live buffer, which keeps only the newest "
                "items. Ask /api/live/items for newer ones.",
            )
        raise HTTPException(status_code=404, detail=f"There is no live item {seq} yet.")
    if item.kind != kind:
        what = {"pose": "a pose", "points": "a sweep", "image": "a camera image"}
        detail = f"Live item {seq} is {what[item.kind]}, not {what[kind]}."
        raise HTTPException(status_code=404, detail=detail)
    return item


def add_live_routes(app: FastAPI) -> None:
    """Add the read-only ``/api/live`` routes to ``app``."""

    @app.get("/api/live/status")
    def live_status() -> LiveStatus:
        """The session's configuration, each topic's state and counts, and the buffer."""
        session = _session(app)
        config = session.config
        buffer = session.buffer.state()
        limits = buffer.limits
        agents = [
            LiveAgent(
                agent_id=agent.agent_id,
                type=agent.agent_type.value,
                fixed_pose=None if isinstance(agent.pose, str) else _pose(agent.pose),
            )
            for agent in config.agents
        ]
        sensors = [
            LiveSensor(
                agent_id=mount.agent_id,
                sensor_id=mount.sensor_id,
                modality=cast(Literal["lidar", "camera"], mount.modality.value),
                body_from_sensor=_pose(mount.body_from_sensor),
            )
            for mount in session.sensors
        ]
        topics = [
            LiveTopicState(
                topic=state.name,
                role=cast(Literal["pose", "point cloud", "camera"], state.role),
                agent_id=state.agent_id,
                sensor_id=state.sensor_id,
                state=cast(Literal["waiting", "subscribed", "refused"], state.state),
                type=state.type,
                problem=state.problem,
                read=state.read,
                converted=state.converted,
                skipped=state.skipped,
                notes=state.notes,
                frame_ids=list(state.frame_ids),
                evicted=state.evicted,
            )
            for state in session.topic_states()
        ]
        return LiveStatus(
            world_frame=config.world_frame,
            stamp=cast(Literal["header", "header_or_receive", "receive"], config.stamp),
            time_frames_topic=None if config.frames is None else config.frames.topic,
            provider=cast(Literal["starting", "running", "stopped"], session.provider_state),
            provider_problem=session.provider_problem,
            agents=agents,
            sensors=sensors,
            topics=topics,
            buffer=LiveBufferState(
                held_items=buffer.held_items,
                held_bytes=buffer.held_bytes,
                latest_seq=buffer.latest_seq,
                oldest_seq=buffer.oldest_seq,
                poses_per_topic=limits.poses_per_topic,
                sweeps_per_topic=limits.sweeps_per_topic,
                images_per_topic=limits.images_per_topic,
                max_bytes=limits.max_bytes,
            ),
        )

    @app.get("/api/live/items")
    def live_items(
        after: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=MAX_PAGE)] = 200,
    ) -> LiveItems:
        """The converted items numbered above ``after``, oldest first, at most ``limit``."""
        page = _session(app).buffer.page(after, limit)
        return LiveItems(
            items=[_item(item) for item in page.items],
            latest_seq=page.latest_seq,
            oldest_seq=page.oldest_seq,
            missed=page.missed,
        )

    @app.get(
        "/api/live/items/{seq}/points",
        response_class=Response,
        responses={200: {"content": {"application/octet-stream": {}}}},
    )
    def live_points(seq: int) -> Response:
        """A sweep as the scene format stores one: little-endian float32 ``x y z intensity``
        per point, in the sensor's frame (``body_from_sensor`` in the status)."""
        sweep = _held(_session(app), seq, "points").data.sweep
        blob = b"" if sweep is None else sweep[0]
        return Response(content=blob, media_type="application/octet-stream")

    @app.get(
        "/api/live/items/{seq}/image",
        response_class=Response,
        responses={200: {"content": {"image/png": {}}}},
    )
    def live_image(seq: int) -> Response:
        """A camera image as the PNG file ``ros2 convert`` would write for it."""
        picture = _held(_session(app), seq, "image").data.picture
        png = b"" if picture is None else picture[0]
        return Response(content=png, media_type="image/png")
