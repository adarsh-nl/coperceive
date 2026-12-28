# SPDX-License-Identifier: Apache-2.0
"""The time steps of a live ROS 2 session, for the viewer's growing timeline.

A step is made by the code that makes the steps of a converted scene
(:func:`coperceive.ros2.convert.scene_from_messages`), run on the messages the live buffer
holds around it: ``time.frames`` included, a sweep stands where its agent has a pose at the
step's time, the boxes of a detections topic stand where ``ros2 convert`` writes them, and a
missing pose stays missing. A step is made once and then never changes: every pose, point
cloud and camera topic has gone past its time, or has been silent for :data:`WAIT_NS`. Then a
detector that is still behind gets :data:`DETECTOR_WAIT_NS` more, because detectors are often
slow; boxes that come later than that are counted, and never drawn at another time. Steps are
made when a reader asks, and before the buffer lets go of a message that a step not made yet
may need, so no step depends on a reader being quick.
Rules: ``docs/design/v02-b10-ros2-bridge.md``.
"""

from __future__ import annotations

import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, replace
from heapq import nlargest
from typing import Any, cast

from coperceive.evaluation.geometry import WorldBox
from coperceive.evaluation.predictions import PredictionBox
from coperceive.evalview import place_box, unscored_row
from coperceive.model import Annotation
from coperceive.ros2.convert import ConvertError, Report, TopicReport, scene_from_messages
from coperceive.ros2.detections import Box
from coperceive.ros2.live import LiveItem, LiveSession
from coperceive.se3 import SE3
from coperceive.viewdata import frame_document, points_to_world, pose_times

LIVE_SCENE_ID = "live:ros2"  # no scene folder has this name: a scene id cannot hold a colon
MAX_STEPS = 1200  # the newest steps kept (two minutes at ten steps a second)
WAIT_NS = 2_000_000_000  # a topic silent for this long is no longer waited for
DETECTOR_WAIT_NS = 1_000_000_000  # the longest a step that is final otherwise waits for boxes
MAX_STEP_BOXES = 500  # boxes one step shows: ground truth first, then the highest scores
MAX_BOXES = 50_000  # boxes the timeline holds; the oldest steps let go of theirs first
MAX_PAGE_BOXES = 5000  # an answer ends with the step that reaches this many boxes


class NotOnTimeline(LookupError):
    """There is no such step or sweep. ``left``: there was one, and it is gone."""

    def __init__(self, message: str, *, left: bool = False) -> None:
        super().__init__(message)
        self.left = left


@dataclass(frozen=True)
class Step:
    """One time step. ``sweeps`` says which live item is each drawn sweep, and where its
    sensor stood: ``(agent, sensor) -> (item number, world <- sensor)``."""

    number: int  # from 1, in time order
    document: dict[str, object]
    sweeps: dict[tuple[str, str], tuple[int, SE3]]
    boxes: int = 0  # ground truth boxes, in the document, and predictions
    predictions: tuple[tuple[int, PredictionBox, WorldBox], ...] = ()  # each with its number


@dataclass
class BoxCounts:
    """What became of the boxes of one detections topic. The others still wait for a step."""

    came: int = 0
    drawn: int = 0  # on a step, those beyond MAX_STEP_BOXES included
    undrawn: int = 0  # no step near, no pose there, or another message is nearer to the step
    late: int = 0  # their step was final when they came
    unplaced: int = 0  # left the buffer before their step was made


@dataclass(frozen=True)
class StepPage:
    documents: tuple[dict[str, object], ...]
    last: int  # the number of the last step in this page, or the ``after`` that was asked for
    latest: int  # the number of the newest step
    late: int  # items that came after the timeline had gone past their time
    drawn: int  # sweeps on a step
    undrawn: int  # sweeps on no step: their agent has no pose there, or no step is near
    unplaced: int  # items that left the buffer while their step waited for a topic
    waited_for: tuple[str, ...]  # the topics the timeline waited for when those left
    boxes: dict[str, BoxCounts]  # by detections topic; no other count has boxes in it
    ended: bool  # the ROS 2 client has stopped: no step will follow


class LiveTimeline:
    """The steps of one session, from what its buffer holds when the timeline is made.
    Nothing runs in the background: a reader's call to :meth:`page` places what has arrived
    since the last time, and so does the session before the buffer drops what is not placed
    (:meth:`_leaving`, on the thread of the ROS 2 client)."""

    def __init__(self, session: LiveSession, clock: Callable[[], int] = time.time_ns) -> None:
        self._session = session
        self._clock = clock  # the clock of the items' receive times
        self._lock = threading.Lock()
        self._steps: dict[int, Step] = {}  # by time, oldest first
        self._latest = 0
        self._until: int | None = None  # every step up to this time is made
        self._seen = 0  # the number of the newest item read
        self._started: int | None = None  # when the first item was received
        self._newest: dict[str, int] = {}  # the newest time of each topic read
        self._received: dict[str, int] = {}  # when its newest item was received
        self._late = self._drawn = self._undrawn = self._unplaced = 0
        self._waiting: set[int] = set()  # items read whose step is not made yet
        self._behind: list[str] = []  # the topics that hold the next step back
        self._waited_for: set[str] = set()
        self._ready: deque[tuple[int, int]] = deque()  # final but for boxes: up to when, since
        frames = session.config.frames
        agents = session.config.agents
        self._boxes = {entry.topic: BoxCounts() for a in agents for entry in a.detections}
        # The boxes and images of an agent with a fixed pose and no time.frames: that pose is
        # written at their times, so they make steps.
        self._makers = {
            entry.topic
            for agent in agents
            if frames is None and isinstance(agent.pose, SE3)
            for entry in (*agent.detections, *agent.cameras)
        }
        self._newest_boxes: dict[str, int] = {}  # as _newest and _received, for detections
        self._received_boxes: dict[str, int] = {}
        self._tolerance = 0 if frames is None else frames.tolerance_us
        # How far before a step a message may be that the step still needs: the poses it is
        # interpolated from are the furthest.
        self._reach = 0 if frames is None else 2 * self._tolerance + frames.max_pose_gap_us
        session.leaving = self._leaving

    def page(self, after: int, limit: int) -> StepPage:
        """At most ``limit`` steps numbered above ``after``, oldest first."""
        with self._lock:
            ended = self._advance()
            steps: list[Step] = []
            boxes = 0
            for step in self._steps.values():
                if len(steps) == limit or boxes >= MAX_PAGE_BOXES:
                    break
                if step.number > after:
                    steps.append(step)
                    boxes += step.boxes
            return StepPage(
                tuple(self._document(step) for step in steps),
                steps[-1].number if steps else after,
                self._latest,
                self._late,
                self._drawn,
                self._undrawn,
                self._unplaced,
                tuple(sorted(self._waited_for)),
                {name: replace(counts) for name, counts in self._boxes.items()},
                ended,
            )

    def document(self, time_us: int) -> dict[str, object]:
        with self._lock:
            return self._document(self._step(time_us))

    def world_points(self, time_us: int, agent_id: str, sensor_id: str) -> bytes:
        """World ``x y z`` float32 of one drawn sweep, as the viewer reads a scene's."""
        with self._lock:
            sweep = self._step(time_us).sweeps.get((agent_id, sensor_id))
        if sweep is None:
            raise NotOnTimeline(f"{agent_id} {sensor_id} has no sweep drawn at {time_us} us.")
        item = self._session.buffer.item(sweep[0])
        if item is None or item.data.sweep is None:
            raise NotOnTimeline(
                f"The sweep of {agent_id} {sensor_id} at {time_us} us has left the live buffer, "
                "which keeps only the newest sweeps. Go to a newer step.",
                left=True,
            )
        return points_to_world(item.data.sweep[0], sweep[1])

    def _step(self, time_us: int) -> Step:
        step = self._steps.get(time_us)
        if step is None:
            oldest = next(iter(self._steps), None)
            if oldest is not None and time_us < oldest:
                raise NotOnTimeline(
                    f"The step at {time_us} us has left the live timeline, which keeps the "
                    f"newest {MAX_STEPS} steps. Go to a newer step.",
                    left=True,
                )
            raise NotOnTimeline(f"The live timeline has no step at {time_us} us.")
        return step

    def _document(self, step: Step) -> dict[str, object]:
        """The step for the viewer: a detector's boxes as the rows of a run that is not
        evaluated, and without the sweeps whose points have left the buffer, which are listed
        in ``gone_sensors``."""
        held = self._session.buffer.item
        gone = {key for key, (seq, _) in step.sweeps.items() if held(seq) is None}
        rows = cast(list[dict[str, Any]], step.document["point_sensors"])
        left = [row for row in rows if (row["agent_id"], row["sensor_id"]) not in gone]
        predictions = [unscored_row(*item) for item in step.predictions]
        points = {"point_sensors": left, "gone_sensors": _names(gone)}
        return {**step.document, **points, "predictions": predictions}

    def _leaving(self, items: list[LiveItem]) -> None:
        """The buffer lets ``items`` go next and still holds them: make the steps that are
        final first, so that nothing is lost because no reader asked in time, and do not wait
        for a slow detector with those that need ``items``. What still waits for a topic then
        is counted."""
        with self._lock:
            needed = max((at for at in map(self._last_step, items) if at is not None), default=None)
            made = needed is None or (self._until is not None and needed <= self._until)
            if made and all(item.seq <= self._seen for item in items):
                return  # no step to come needs them
            self._advance(needed)
            waiting = [item for item in items if item.seq in self._waiting]
            self._waiting.difference_update(item.seq for item in waiting)
            for item in waiting:
                if item.data.boxes is None:
                    self._unplaced += 1
                    self._waited_for.update(self._behind)
                else:
                    self._boxes[item.topic].unplaced += len(item.data.boxes)

    def _last_step(self, item: LiveItem) -> int | None:
        """The latest time of a step that may need ``item``, or None when no step does. The
        steps up to it are made without waiting for a detector when the item leaves the buffer,
        so it is no later than the placement needs."""
        data, frames = item.data, self._session.config.frames
        if data.pose is not None:
            return data.time_us + self._reach
        if data.picture is not None and item.topic not in self._makers:
            return None  # an image is on no live step
        if frames is not None and item.topic == frames.topic:
            # Its step keeps a message that is nearer to it than to the next step, and that
            # message is a tolerance from both at most.
            return data.time_us + 2 * self._tolerance
        return data.time_us + self._tolerance

    def _advance(self, needed: int | None = None) -> bool:
        """Read the new items and make the steps that are final now, those up to ``needed``
        without waiting for a detector; whether the ROS 2 client had stopped before the items
        were read, so that no step will follow."""
        ended = self._session.provider_state == "stopped"
        for item in self._session.buffer.page(self._seen, sys.maxsize).items:
            name, time_us = item.topic, item.data.time_us
            self._seen = item.seq
            if item.data.boxes is not None:
                self._read_boxes(item, item.data.boxes)
                continue
            if self._started is None:
                self._started = item.receive_ns
            self._newest[name] = max(self._newest.get(name, time_us), time_us)
            self._received[name] = item.receive_ns
            if self._until is not None and time_us <= self._until:
                self._late += 1
            elif self._makes_steps(item) or (item.data.sweep is not None and item.data.sweep[1]):
                self._waiting.add(item.seq)
        until = self._settled(ended)
        if until is not None and not ended:
            until = self._with_detectors(until, needed)
        if until is not None and (self._until is None or until > self._until):
            held = self._session.buffer.page(0, sys.maxsize).items
            read = tuple(item for item in held if item.seq <= self._seen)
            self._place(read, self._until, until, ended)
            self._until = until
        return ended

    def _read_boxes(self, item: LiveItem, boxes: tuple[object, ...]) -> None:
        name, time_us = item.topic, item.data.time_us
        if name in self._makers and self._started is None:
            self._started = item.receive_ns
        self._newest_boxes[name] = max(self._newest_boxes.get(name, time_us), time_us)
        self._received_boxes[name] = item.receive_ns
        self._boxes[name].came += len(boxes)
        if self._until is not None and time_us <= self._until - self._tolerance:
            # No step still to come is near enough. Was there one?
            near = any(abs(at - time_us) <= self._tolerance for at in self._steps)
            if near or name in self._makers:
                self._boxes[name].late += len(boxes)
            else:
                self._boxes[name].undrawn += len(boxes)
        elif boxes:
            self._waiting.add(item.seq)

    def _makes_steps(self, item: LiveItem) -> bool:
        """A pose, or a sweep of the ``time.frames`` topic: done with once the timeline has
        passed its own time. Another sweep may still belong to a step a tolerance later."""
        frames = self._session.config.frames
        return item.data.pose is not None or (frames is not None and item.topic == frames.topic)

    def _settled(self, ended: bool) -> int | None:
        """The time up to which no later pose, sweep or image changes a step, when topics send
        in time order; None while a topic is waited for that has sent nothing yet. Boxes move
        it on only where they make steps, and only while every other topic is silent."""
        newest, started, now = self._newest, self._started, self._clock()
        if started is None:
            if not (ended and self._newest_boxes):
                return None
            started = now
        waited = [
            topic.name
            for topic in self._session.topic_states()
            if topic.state == "subscribed"
            and topic.role != "detections"
            and not ended
            and now - self._received.get(topic.name, started) <= WAIT_NS
        ]
        self._behind = [name for name in waited if name not in newest]
        if self._behind:
            return None
        if not waited:
            makers = {n: at for n, at in self._newest_boxes.items() if n in self._makers or ended}
            sending = [at for n, at in makers.items() if now - self._received_boxes[n] <= WAIT_NS]
            done = [min(sending)] if sending and not ended else makers.values()
            return max([*newest.values(), *done])
        slowest = min(waited, key=lambda name: newest[name])
        self._behind = [slowest]
        until = newest[slowest]
        frames = self._session.config.frames
        if frames is not None:
            until -= frames.tolerance_us  # a sweep up to this much later may be the nearest
            if frames.topic in waited:  # its newest step may lose a sweep to the next one
                until = min(until, newest[frames.topic] - 1)
        return until

    def _with_detectors(self, until: int, needed: int | None) -> int:
        """How much of the time up to ``until`` is final for the boxes too: each detector has
        gone past it, is silent, or was waited for long enough."""
        now = self._clock()
        behind = [
            at - self._tolerance  # boxes up to this much later may be the nearest
            for name, at in self._newest_boxes.items()
            if now - self._received_boxes[name] <= WAIT_NS
        ]
        if not self._ready or until > self._ready[-1][0]:
            self._ready.append((until, now))
        while len(self._ready) > 1 and now - self._ready[1][1] >= DETECTOR_WAIT_NS:
            self._ready.popleft()
        if not behind:
            return until
        final = min(behind)
        if now - self._ready[0][1] >= DETECTOR_WAIT_NS:
            final = max(final, self._ready[0][0])
        if needed is not None:
            final = max(final, needed)
        return min(until, final)

    def _place(
        self, items: tuple[LiveItem, ...], since: int | None, until: int, ended: bool
    ) -> None:
        """Make the steps after ``since`` up to ``until``."""
        tolerance = self._tolerance
        near = [i for i in items if since is None or i.data.time_us >= since - self._reach]
        # The sweeps whose step, if they have one, is made by now: each is looked at once.
        last = until if ended else until - tolerance
        boxed = [i for i in near if i.data.boxes and i.seq in self._waiting]
        self._waiting -= {
            i.seq
            for i in near
            if i.data.boxes is None and i.data.time_us <= (until if self._makes_steps(i) else last)
        }
        sweeps = {
            i.seq
            for i in near
            if i.data.sweep is not None
            and i.data.sweep[1] > 0
            and i.data.time_us <= last
            and (since is None or i.data.time_us > since - tolerance)
        }
        report = Report(LIVE_SCENE_ID)
        for topic in self._session.topics.values():
            report.topics[topic.name] = TopicReport(topic.name, "", topic.role)
        try:
            messages = ((item.topic, item.data) for item in near)
            parts = scene_from_messages(self._session.config, LIVE_SCENE_ID, messages, report)
        except ConvertError:  # no time step or no pose among them: nothing can be placed
            self._undrawn += len(sweeps)
            self._count_boxes(boxed, {}, since, until, last)
            return
        scene = parts.scene
        self._count_boxes(boxed, parts.placed, since, until, last)
        # The conversion passes a sweep's bytes on as they are, so the object says which item
        # it is. (All sweeps without a point share one object; those are never looked up.)
        seqs = {id(i.data.sweep[0]): i.seq for i in near if i.data.sweep is not None}
        poses = {(a.agent_id, p.time_us): p.world_from_body for a in scene.agents for p in a.poses}
        placed: dict[int, dict[tuple[str, str], tuple[int, SE3]]] = {}
        unposed: dict[int, set[tuple[str, str]]] = {}  # drawn nowhere: the viewer names them
        for cloud in scene.point_clouds:
            pose = poses.get((cloud.agent_id, cloud.time_us))
            if pose is None:
                unposed.setdefault(cloud.time_us, set()).add((cloud.agent_id, cloud.sensor_id))
            if pose is None or cloud.count == 0:
                continue
            seq = seqs[id(cloud.xyz_i_f32)]
            sweeps.discard(seq)
            if cloud.time_us <= until:  # on a step that is made
                self._waiting.discard(seq)
            mount = scene.sensor(cloud.agent_id, cloud.sensor_id).body_from_sensor
            at = placed.setdefault(cloud.time_us, {})
            at[(cloud.agent_id, cloud.sensor_id)] = (seq, pose.compose(mount))
        self._undrawn += len(sweeps)
        times = [t for t in pose_times(scene) if t <= until and (since is None or t > since)]
        self._drawn += sum(len(placed.get(time_us, {})) for time_us in times)
        self._latest += max(0, len(times) - MAX_STEPS)  # older ones would leave at once
        truth: dict[int, list[Annotation]] = {}
        for ann in scene.annotations:
            truth.setdefault(ann.time_us, []).append(ann)
        found: dict[int, list[PredictionBox]] = {}
        for box in parts.predicted or ():
            found.setdefault(box.time_us, []).append(box)
        for time_us in times[-MAX_STEPS:]:
            shown = truth.get(time_us, [])[:MAX_STEP_BOXES]
            boxes = found.get(time_us, [])
            only = replace(scene, annotations=tuple(shown)) if scene.annotations else scene
            document = frame_document(only, time_us)
            document["unposed_sensors"] = _names(unposed.get(time_us, set()))
            document["uncalibrated_cameras"] = []  # images are recorded, not shown live
            rows = list(enumerate(boxes))
            if len(rows) > MAX_STEP_BOXES - len(shown):
                rows = nlargest(MAX_STEP_BOXES - len(shown), rows, key=lambda row: row[1].score)
            total = len(shown) + len(rows)
            document["boxes_left_out"] = len(truth.get(time_us, [])) + len(boxes) - total
            document["gone_boxes"] = 0
            self._latest += 1
            self._steps[time_us] = Step(
                self._latest,
                document,
                placed.get(time_us, {}),
                total,
                tuple((number, box, place_box(scene, box)) for number, box in rows),
            )
        for time_us in list(self._steps)[:-MAX_STEPS]:
            del self._steps[time_us]
        held = sum(step.boxes for step in self._steps.values())
        for time_us, step in self._steps.items():
            if held <= MAX_BOXES:
                break
            if step.boxes:
                held -= step.boxes
                emptied: dict[str, object] = {**step.document, "boxes": []}
                emptied["gone_boxes"] = step.boxes
                self._steps[time_us] = replace(step, document=emptied, boxes=0, predictions=())

    def _count_boxes(
        self,
        items: list[LiveItem],
        placed: dict[str, dict[int, tuple[Box, ...]]],
        since: int | None,
        until: int,
        last: int,
    ) -> None:
        """Settle what became of the boxes of ``items``: ``placed`` holds each message's boxes
        as they came in, so the object says which message it is."""
        at = {id(found): when for steps in placed.values() for when, found in steps.items()}
        for item in items:
            found = item.data.boxes or ()
            counts, when = self._boxes[item.topic], at.get(id(found))
            if when is None and item.data.time_us <= last:
                counts.undrawn += len(found)
            elif when is None or when > until:
                continue  # its step is not made yet
            elif since is not None and when <= since:
                counts.late += len(found)  # nearest to a step that was final already
            else:
                counts.drawn += len(found)
            self._waiting.discard(item.seq)


def _names(keys: set[tuple[str, str]]) -> list[dict[str, str]]:
    return [{"agent_id": agent, "sensor_id": sensor} for agent, sensor in sorted(keys)]
