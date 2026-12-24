# SPDX-License-Identifier: Apache-2.0
"""NDJSON progress for the login-node commands the desktop app runs over SSH.

With ``--progress-json``, ``dataset index`` and ``remote scan`` print one JSON object per
line on stdout, each flushed as it is written, so the app can tell a slow command from a
stuck one: ``started`` first (right after argument parsing, before any heavy import), then
``loading`` every few seconds while the command's modules import, then the command's own
events, and last exactly one ``result`` line carrying the command's usual JSON document.
``validate --progress-json`` prints the same lines, and a ``working`` line every few
seconds while it reads and checks, so a long quiet step is not taken for a hang.

On a busy login node with the environment on a network file system, Python start-up and
imports took 15-46 s before a command did any work (2026-12-04); ``dataset index``'s own
work took 2.5-5 s. Without these lines the app could not tell that wait from a hang.

This module is imported before the heavy ones, so it uses the standard library only.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Mapping

PROGRESS_SCHEMA = "coperceive-progress-1"
LOADING_INTERVAL_S = 5.0


class ProgressStream:
    """Prints progress lines; one lock keeps the heartbeat thread's lines whole."""

    def __init__(
        self,
        *,
        interval_s: float = LOADING_INTERVAL_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._interval_s = interval_s
        self._clock = clock
        self._lock = threading.Lock()
        self._started = clock()

    def emit(self, fields: Mapping[str, object]) -> None:
        """One line: the schema, then ``fields`` (which hold ``event``)."""
        with self._lock:
            self._write(fields)

    def started(self) -> None:
        self.emit({"event": "started"})

    def result(self, document: Mapping[str, object]) -> None:
        """The last line: the command's usual document, unchanged, on one line."""
        self.emit({"event": "result", "document": document})

    def loading(self, event: str = "loading") -> _Loading:
        """A ``with`` block during which a daemon thread prints ``event`` lines."""
        return _Loading(self, event)

    def _beat(self, stop: threading.Event, event: str) -> None:
        while not stop.wait(self._interval_s):
            with self._lock:
                if stop.is_set():
                    return
                elapsed = round(self._clock() - self._started, 1)
                self._write({"event": event, "elapsed_s": elapsed})

    def _stop(self, stop: threading.Event) -> None:
        with self._lock:
            stop.set()

    def _write(self, fields: Mapping[str, object]) -> None:
        line = json.dumps({"schema": PROGRESS_SCHEMA, **fields}, separators=(",", ":"))
        print(line, flush=True)


class _Loading:
    """``loading`` lines (or the named event's) until the block ends, and none after it:
    the thread checks the stop flag under the lock it prints with, and leaving the block
    waits for it.

    A class rather than ``contextlib.contextmanager``, so type checkers know it never
    swallows an exception (names imported inside the block stay bound).
    """

    def __init__(self, stream: ProgressStream, event: str) -> None:
        self._stream = stream
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=stream._beat,  # pyright: ignore[reportPrivateUsage]
            args=(self._stop, event),
            name="coperceive-progress",
            daemon=True,
        )

    def __enter__(self) -> None:
        self._thread.start()

    def __exit__(self, *_exc: object) -> None:
        self._stream._stop(self._stop)  # pyright: ignore[reportPrivateUsage]
        self._thread.join(timeout=1.0)


__all__ = ["LOADING_INTERVAL_S", "PROGRESS_SCHEMA", "ProgressStream"]
