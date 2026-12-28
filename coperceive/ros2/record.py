# SPDX-License-Identifier: Apache-2.0
"""Recording a live ROS 2 session into a new scene folder.

From the start to the stop, both asked for by the user, every message the session converts
is kept in memory. The stop writes them with the code of ``ros2 convert``
(:func:`coperceive.ros2.convert.scene_from_messages`, then
:func:`~coperceive.ros2.convert.write_scene_folder`), so the scene is the one
``ros2 convert`` would write for a recording of the same messages, and so is the predictions
run that a detector's boxes go to, in the folder ``predictions`` beside the scene
(:mod:`coperceive.ros2.detections`). The two are written together or not at all. Nothing that
exists is written over, and a recording that could not be written is kept until the user
saves it under another name or discards it.
"""

from __future__ import annotations

import copy
import os
import re
import threading
from dataclasses import dataclass, replace
from pathlib import Path

from coperceive.adapters.scene_paths import ScenePathError, reserved_on_windows, scene_path
from coperceive.ros2 import detections
from coperceive.ros2.convert import (
    MAX_SCENE_BOXES,
    MAX_SCENE_IMAGE_BYTES,
    MAX_SCENE_POINT_BYTES,
    Converted,
    ConvertError,
    Report,
    TopicReport,
    format_report,
    merge_counts,
    scene_from_messages,
    write_scene_folder,
)
from coperceive.ros2.live import LiveSession, data_bytes

_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_APP_FOLDERS = ("annotation-patches", "exports", "maps", "predictions")  # beside the scenes
_ADVICE = detections.Advice(
    run="Choose another name for the predictions run",
    name="Choose another name for the predictions run",
    scene="another name for the scene",
    again="save again",
)
_NOTHING_HELD = {"points": 0, "images": 0, "boxes": 0}


class RecordError(ValueError):
    """Refused, or not written; the message says what the user can do. ``conflict``: the
    request does not fit what the recorder is doing, or the folder exists."""

    def __init__(self, message: str, *, conflict: bool = False) -> None:
        super().__init__(message)
        self.conflict = conflict


@dataclass(frozen=True)
class RecordingState:
    state: str  # idle, recording, writing, unsaved or saved
    scene_id: str | None = None
    messages: int = 0  # converted messages kept
    held_bytes: int = 0  # of their sweeps, images and boxes
    problem: str | None = None  # why it stopped by itself, or was not written
    summary: str | None = None  # of the saved scene, as ros2 convert prints it
    # The predictions run a detector's boxes go to; None: no such topic, or nothing to write.
    run_id: str | None = None


class Recorder:
    """The one recording of a session at a time, into a new folder under ``root``."""

    def __init__(self, session: LiveSession, root: Path) -> None:
        self._session = session
        self._root = root
        self._lock = threading.Lock()
        self._now = RecordingState("idle")
        self._messages: list[tuple[str, Converted]] = []
        self._report = Report("")
        self._held = dict(_NOTHING_HELD)  # bytes, and for boxes their number
        self._bytes = 0
        session.listener = self._take

    def state(self) -> RecordingState:
        with self._lock:
            return self._now

    def start(self, name: str, run_id: str | None = None) -> RecordingState:
        run = self._plan_run(self._new_folder(name), run_id)
        with self._lock:
            if self._now.state in ("recording", "writing", "unsaved"):
                raise RecordError(
                    f"The recording {self._now.scene_id} is not saved yet. Save or discard it, "
                    "then start another.",
                    conflict=True,
                )
            self._forget()
            for topic in self._session.topics.values():
                self._report.topics[topic.name] = TopicReport(topic.name, "", topic.role)
            self._now = RecordingState("recording", name, run_id=run and run.meta.run_id)
            self._session.unsaved = name
            return self._now

    def save(self, name: str | None = None, run_id: str | None = None) -> RecordingState:
        """Stop recording and write the scene and its predictions run, under ``name`` and
        ``run_id`` when they are given."""
        with self._lock:
            if self._now.state not in ("recording", "unsaved"):
                raise RecordError("There is no recording to save.", conflict=True)
            started = self._now.scene_id or ""
            scene_id = started if name is None else name
            messages, report = self._messages, copy.deepcopy(self._report)
            planned = self._now.run_id
            wanted = planned if run_id is None else run_id
            kept = RecordingState("writing", scene_id, len(messages), self._bytes, run_id=wanted)
            self._now = kept
        for topic in self._session.topics.values():  # also those without a message
            row = report.topics[topic.name]
            row.type = topic.report.type or "no message"
            entry = self._session.config.detection_topic(topic.name)
            if entry is not None and entry.layout is not None:  # without one it is refused
                where = "from the configuration; a live message carries no definition"
                row.facts.append(f"layout: {entry.layout} ({where})")
        report.scene_id = scene_id
        report.framed = self._session.config.frames is not None
        try:
            folder = self._new_folder(scene_id)
            run = self._plan_run(folder, wanted)
            parts = scene_from_messages(
                self._session.config, scene_id, messages, report, run and run.meta.run_id
            )
            run = None if parts.predicted is None else run
            with detections.written_run(run, parts.predicted or ()):
                write_scene_folder(parts.scene, parts.files, folder)
        except Exception as exc:
            conflict = isinstance(exc, RecordError) and exc.conflict
            why = str(exc) or type(exc).__name__
            problem = f"The recording was not saved: {why}"
            with self._lock:
                self._now = replace(
                    kept, state="unsaved", scene_id=started, problem=problem, run_id=planned
                )
            if isinstance(exc, ConvertError | RecordError | OSError | detections.DetectionError):
                conflict = conflict or isinstance(exc, detections.DetectionError)
                raise RecordError(problem, conflict=conflict) from None
            raise
        with self._lock:
            self._forget()
            self._session.unsaved = None
            written = run and run.meta.run_id
            self._now = replace(kept, state="saved", summary=format_report(report), run_id=written)
            return self._now

    def discard(self) -> RecordingState:
        with self._lock:
            if self._now.state not in ("recording", "unsaved"):
                raise RecordError("There is no recording to discard.", conflict=True)
            self._forget()
            self._session.unsaved = None
            self._now = RecordingState("idle")
            return self._now

    def _forget(self) -> None:
        self._messages = []
        self._report = Report("")
        self._held = dict(_NOTHING_HELD)
        self._bytes = 0

    def _take(self, name: str, counted: TopicReport, item: Converted | None) -> None:
        """One message the session counted, from the thread of the ROS 2 client."""
        with self._lock:
            if self._now.state != "recording":
                return
            if item is not None and item.pose is None:
                size, unit = data_bytes(item), "bytes"
                if item.boxes is not None:
                    kind, limit = "boxes", MAX_SCENE_BOXES
                    size, unit = len(item.boxes), "boxes"
                elif item.sweep is not None:
                    kind, limit = "points", MAX_SCENE_POINT_BYTES
                else:
                    kind, limit = "images", MAX_SCENE_IMAGE_BYTES
                if self._held[kind] + size > limit:
                    problem = (
                        f"The recording stopped by itself: its {kind} reached the limit of "
                        f"{limit} {unit}, the most one scene may hold. Save it, then start another."
                    )
                    self._now = replace(self._now, state="unsaved", problem=problem)
                    return
                self._held[kind] += size
                self._bytes += data_bytes(item)
            row = self._report.topics[name]
            row.read += 1
            merge_counts(row, counted)
            if item is not None:
                row.converted += 1
                self._messages.append((name, item))
            messages = len(self._messages)
            self._now = replace(self._now, messages=messages, held_bytes=self._bytes)

    def _plan_run(self, folder: Path, run_id: str | None) -> detections.PlannedRun | None:
        """The predictions run of a recording into ``folder``, by the checks of ``ros2
        convert``, or None when no topic of the configuration is a detector's, or when each of
        those was refused before it gave a message: a refused topic stays refused."""
        entries = [entry for agent in self._session.config.agents for entry in agent.detections]
        if all(entry.ground_truth for entry in entries):
            if run_id is None:
                return None
            raise RecordError(
                "The configuration has no detections topic with a source, so a recording writes "
                "no predictions run. Leave its name out."
            )
        if run_id is not None and (
            not _NAME.fullmatch(run_id) or run_id.endswith(".") or reserved_on_windows(run_id)
        ):
            raise RecordError(
                "The name of a predictions run has 1 to 64 letters, digits, dots, dashes and "
                "underscores, starts with a letter or a digit, does not end in a dot and is not a "
                "name Windows reserves. Choose another name for the predictions run."
            )
        config = self._session.config
        sources = {entry.topic for entry in entries if not entry.ground_truth}
        states = [topic for topic in self._session.topic_states() if topic.name in sources]
        if all(topic.state == "refused" and not topic.converted for topic in states):
            return None
        try:
            return detections.plan_run(config, folder, None, run_id, _ADVICE)
        except detections.DetectionError as exc:
            raise RecordError(str(exc), conflict=True) from None

    def _new_folder(self, name: str) -> Path:
        """The folder of a new scene called ``name``, directly under the served root."""
        if not _NAME.fullmatch(name) or name.endswith((".", ".partial")):
            raise RecordError(
                "A scene name has 1 to 64 letters, digits, dots, dashes and underscores, starts "
                "with a letter or a digit, and does not end in a dot or in .partial. Choose "
                "another name."
            )
        if name.lower() in _APP_FOLDERS:
            raise RecordError(f"{name} is a folder the app uses. Choose another name.")
        if (self._root / "manifest.json").is_file():
            raise RecordError(
                "The folder this server serves is itself a scene, so nothing can be recorded "
                "beside it. Start coperceive ros2 live again with --root set to the folder that "
                "holds the scenes."
            )
        try:
            folder = scene_path(self._root, name)
        except ScenePathError as exc:
            raise RecordError(f"{name} cannot be used ({exc}). Choose another name.") from None
        if os.path.lexists(folder):
            raise RecordError(
                f"The served folder already holds {name}, and a recording never writes over "
                "anything. Choose another name.",
                conflict=True,
            )
        return folder
