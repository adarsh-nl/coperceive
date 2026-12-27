# SPDX-License-Identifier: Apache-2.0
"""The ``/api/live`` routes: what a ``coperceive ros2 live`` session converted, the time
steps the viewer draws, and the recording of the session into a new scene.

They are added to every app by :func:`coperceive.app.server.create_app` and answer 404
unless the server was started by ``coperceive ros2 live`` (``app.state.live``), so the
app's own guard (token, Host and CSRF rules) covers them like every other ``/api`` route.
Only the three recording routes write, and only a new scene folder under the served root.
Nothing here imports ROS: the session (:mod:`coperceive.ros2.live`) holds converted items.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Literal, TypeVar, cast

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel

from coperceive.adapters.naming import display_names
from coperceive.model import Agent
from coperceive.ros2.live import LiveItem, LiveSession
from coperceive.ros2.record import Recorder, RecordError, RecordingState
from coperceive.ros2.timeline import LIVE_SCENE_ID, MAX_STEPS, LiveTimeline, NotOnTimeline
from coperceive.se3 import SE3

MAX_PAGE = 1000  # items in one answer of /api/live/items
_T = TypeVar("_T")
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


class LiveRecording(BaseModel):
    """The session's one recording. ``unsaved``: it takes in nothing more and is kept in
    memory until it is saved or discarded; ``problem`` says why."""

    state: Literal["idle", "recording", "writing", "unsaved", "saved"]
    scene_id: str | None
    messages: int
    held_bytes: int
    problem: str | None
    summary: str | None  # of the saved scene, as ros2 convert prints it


class LiveSteps(BaseModel):
    """Time steps numbered above ``after``, oldest first, each as the frame document of a
    scene (``/api/scenes/{scene_id}/frame``) with ``unposed_sensors`` (sweeps whose agent has
    no pose at the step) and ``gone_sensors`` (sweeps that have left the live buffer)."""

    frames: list[dict[str, object]]
    last_step: int  # pass it as ``after`` in the next request
    latest_step: int  # above last_step: ask again at once
    max_steps: int  # the server keeps this many steps
    provider: Literal["starting", "running", "stopped"]
    provider_problem: str | None
    ended: bool  # no step will follow latest_step
    time_frames_topic: str | None  # time.frames of the configuration
    late: int  # items that came after the timeline had gone past their time
    drawn: int  # sweeps on a step
    undrawn: int  # sweeps on no step
    unplaced: int  # items that left the buffer while their step waited for a topic
    waited_for: list[str]  # the topics the timeline waited for when those left
    notes: list[str]  # topics that give nothing, each with the reason
    recording: LiveRecording


class RecordingStart(BaseModel):
    scene_id: str


class RecordingSave(BaseModel):
    scene_id: str | None = None  # another name than the one it was started with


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


def _notes(session: LiveSession) -> list[str]:
    notes: list[str] = []
    for topic in session.topic_states():
        if topic.state == "waiting":
            notes.append(f"{topic.name}: no publisher yet.")
        elif topic.state == "refused":
            notes.append(topic.problem or f"{topic.name} was refused.")
        elif topic.read and not topic.converted:
            reason = max(topic.skipped, key=lambda key: topic.skipped[key], default="skipped")
            notes.append(f"{topic.name}: none of {topic.read} messages converted: {reason}.")
    return notes


def _recording(state: RecordingState) -> LiveRecording:
    return LiveRecording.model_validate(state, from_attributes=True)


def _on_timeline(read: Callable[[], _T]) -> _T:
    try:
        return read()
    except NotOnTimeline as exc:
        raise HTTPException(status_code=410 if exc.left else 404, detail=str(exc)) from None


def _record(action: Callable[[], RecordingState]) -> LiveRecording:
    try:
        return _recording(action())
    except RecordError as exc:
        raise HTTPException(status_code=409 if exc.conflict else 400, detail=str(exc)) from None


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
    """Add the ``/api/live`` routes to ``app``."""
    live = cast(LiveSession | None, getattr(app.state, "live", None))
    timeline = None if live is None else LiveTimeline(live)
    recorder = None if live is None else Recorder(live, app.state.root)

    def steps() -> LiveTimeline:
        _session(app)  # 404 on a server without a session
        return cast(LiveTimeline, timeline)

    def recording() -> Recorder:
        _session(app)
        return cast(Recorder, recorder)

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

    @app.get("/api/live/scene")
    def live_scene() -> dict[str, object]:
        """The session as the summary of a scene, without time steps: ``/api/live/steps``
        gives those as they are made."""
        session = _session(app)
        agents = display_names(
            [Agent(agent.agent_id, agent.agent_type, ()) for agent in session.config.agents]
        )
        return {
            "scene_id": LIVE_SCENE_ID,
            "world_frame": session.config.world_frame,
            "clock_unit": "us",
            "agents": [
                {
                    "agent_id": agent.agent_id,
                    "agent_type": agent.agent_type.value,
                    "display_name": agent.display_name,
                }
                for agent in agents
            ],
            "sensors": [
                {
                    "sensor_id": mount.sensor_id,
                    "agent_id": mount.agent_id,
                    "modality": mount.modality.value,
                }
                for mount in session.sensors
            ],
            "times_us": [],
        }

    @app.get("/api/live/steps")
    def live_steps(
        after: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=MAX_STEPS)] = 200,
    ) -> LiveSteps:
        """The time steps numbered above ``after``, and how the session is doing."""
        page = steps().page(after, limit)
        session = _session(app)
        frames = session.config.frames
        return LiveSteps(
            frames=list(page.documents),
            last_step=page.last,
            latest_step=page.latest,
            max_steps=MAX_STEPS,
            provider=cast(Literal["starting", "running", "stopped"], session.provider_state),
            provider_problem=session.provider_problem,
            ended=page.ended,
            time_frames_topic=None if frames is None else frames.topic,
            late=page.late,
            drawn=page.drawn,
            undrawn=page.undrawn,
            unplaced=page.unplaced,
            waited_for=list(page.waited_for),
            notes=_notes(session),
            recording=_recording(recording().state()),
        )

    @app.get("/api/live/frame")
    def live_frame(time_us: int) -> dict[str, object]:
        """One time step again, as ``/api/live/steps`` gives it."""
        return _on_timeline(lambda: steps().document(time_us))

    @app.get(
        "/api/live/points",
        response_class=Response,
        responses={200: {"content": {"application/octet-stream": {}}}},
    )
    def live_step_points(time_us: int, agent_id: str, sensor_id: str) -> Response:
        """A sweep in the world at its step, as ``/api/scenes/{scene_id}/points`` gives one:
        little-endian float32 ``x y z``. 410 once it has left the live buffer."""
        blob = _on_timeline(lambda: steps().world_points(time_us, agent_id, sensor_id))
        return Response(content=blob, media_type="application/octet-stream")

    @app.post("/api/live/recording")
    def start_live_recording(body: RecordingStart) -> LiveRecording:
        """Start recording into a new scene folder under the served root."""
        return _record(lambda: recording().start(body.scene_id))

    @app.post("/api/live/recording/save")
    def save_live_recording(body: RecordingSave) -> LiveRecording:
        """Stop recording and write the scene with the code of ``ros2 convert``."""
        return _record(lambda: recording().save(body.scene_id))

    @app.post("/api/live/recording/discard")
    def discard_live_recording() -> LiveRecording:
        """Stop recording and forget what was recorded; nothing is written."""
        return _record(lambda: recording().discard())
