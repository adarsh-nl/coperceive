# SPDX-License-Identifier: Apache-2.0
"""Recording a live ROS 2 session into a new scene folder.

From the start to the stop, both asked for by the user, every message the session converts
is kept in memory. The stop writes them with the code of ``ros2 convert``
(:func:`coperceive.ros2.convert.scene_from_messages`, then
:func:`~coperceive.ros2.convert.write_scene_folder`), so the scene is the one
``ros2 convert`` would write for a recording of the same messages, except that detected boxes
are counted and not recorded, which the summary and the live card say. An existing folder is
never written to, and a recording that could not be written is kept until the user saves it
under another name or discards it.
"""

from __future__ import annotations

import copy
import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path

from coperceive.adapters.scene_paths import ScenePathError, scene_path
from coperceive.ros2.convert import (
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
    held_bytes: int = 0  # of their sweeps and images
    problem: str | None = None  # why it stopped by itself, or was not written
    summary: str | None = None  # of the saved scene, as ros2 convert prints it


class Recorder:
    """The one recording of a session at a time, into a new folder under ``root``."""

    def __init__(self, session: LiveSession, root: Path) -> None:
        self._session = session
        self._root = root
        self._lock = threading.Lock()
        self._now = RecordingState("idle")
        self._messages: list[tuple[str, Converted]] = []
        self._report = Report("")
        self._bytes = {"points": 0, "images": 0}
        session.listener = self._take

    def state(self) -> RecordingState:
        with self._lock:
            return self._now

    def start(self, name: str) -> RecordingState:
        self._new_folder(name)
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
            self._now = RecordingState("recording", name)
            self._session.unsaved = name
            return self._now

    def save(self, name: str | None = None) -> RecordingState:
        """Stop recording and write the scene, under ``name`` when one is given."""
        with self._lock:
            if self._now.state not in ("recording", "unsaved"):
                raise RecordError("There is no recording to save.", conflict=True)
            started = self._now.scene_id or ""
            scene_id = started if name is None else name
            messages, report = self._messages, copy.deepcopy(self._report)
            kept = RecordingState("writing", scene_id, len(messages), sum(self._bytes.values()))
            self._now = kept
        for topic in self._session.topics.values():  # also those without a message
            report.topics[topic.name].type = topic.report.type or "no message"
        report.scene_id = scene_id
        report.framed = self._session.config.frames is not None
        try:
            folder = self._new_folder(scene_id)
            scene, files = scene_from_messages(self._session.config, scene_id, messages, report)
            write_scene_folder(scene, files, folder)
        except Exception as exc:
            conflict = isinstance(exc, RecordError) and exc.conflict
            why = str(exc) or type(exc).__name__
            problem = f"The recording was not saved: {why}"
            with self._lock:
                self._now = RecordingState(
                    "unsaved", started, kept.messages, kept.held_bytes, problem
                )
            if isinstance(exc, ConvertError | RecordError | OSError):
                raise RecordError(problem, conflict=conflict) from None
            raise
        with self._lock:
            self._forget()
            self._session.unsaved = None
            self._now = RecordingState(
                "saved", scene_id, kept.messages, kept.held_bytes, None, format_report(report)
            )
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
        self._bytes = {"points": 0, "images": 0}

    def _take(self, name: str, counted: TopicReport, item: Converted | None) -> None:
        """One message the session counted, from the thread of the ROS 2 client."""
        with self._lock:
            if self._now.state != "recording":
                return
            if item is not None and item.pose is None and item.boxes is None:
                kind = "points" if item.sweep is not None else "images"
                limit = MAX_SCENE_POINT_BYTES if kind == "points" else MAX_SCENE_IMAGE_BYTES
                if self._bytes[kind] + data_bytes(item) > limit:
                    problem = (
                        f"The recording stopped by itself: its {kind} reached {limit} bytes, the "
                        "most one scene may hold. Save it, then start another."
                    )
                    self._now = RecordingState(
                        "unsaved",
                        self._now.scene_id,
                        self._now.messages,
                        self._now.held_bytes,
                        problem,
                    )
                    return
                self._bytes[kind] += data_bytes(item)
            row = self._report.topics[name]
            row.read += 1
            merge_counts(row, counted)
            if item is not None:
                row.converted += 1
                if item.boxes is None:  # they are not written, so they are not held either
                    self._messages.append((name, item))
            total = sum(self._bytes.values())
            scene_id = self._now.scene_id
            self._now = RecordingState("recording", scene_id, len(self._messages), total)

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
