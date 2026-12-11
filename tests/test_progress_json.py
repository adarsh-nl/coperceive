# SPDX-License-Identifier: Apache-2.0
"""``--progress-json``: one compact JSON object per line, ``loading`` only while loading."""

from __future__ import annotations

import json
import threading

import pytest
from coperceive.progress_json import PROGRESS_SCHEMA, ProgressStream


def _lines(text: str) -> list[dict[str, object]]:
    return [json.loads(line) for line in text.splitlines()]


def test_each_event_is_one_compact_line_with_the_schema_first(
    capsys: pytest.CaptureFixture[str],
) -> None:
    stream = ProgressStream()
    stream.started()
    stream.emit({"event": "scene", "done": 1, "total": 2, "scene_id": "scene é"})
    stream.result({"schema": "doc-1", "nested": {"list": [1, 2]}})
    out = capsys.readouterr().out
    assert out.splitlines()[0] == '{"schema":"coperceive-progress-1","event":"started"}'
    assert out.isascii()
    events = _lines(out)
    assert [event["event"] for event in events] == ["started", "scene", "result"]
    assert all(next(iter(event)) == "schema" for event in events)
    assert {event["schema"] for event in events} == {PROGRESS_SCHEMA}
    assert events[1]["scene_id"] == "scene é"
    assert events[2]["document"] == {"schema": "doc-1", "nested": {"list": [1, 2]}}


def test_loading_beats_while_the_block_runs_and_never_after_it(
    capsys: pytest.CaptureFixture[str],
) -> None:
    readings: list[float] = []

    def clock() -> float:
        readings.append(7.0 if readings else 0.0)  # started at 0, every beat at 7 s
        return readings[-1]

    stream = ProgressStream(interval_s=0.01, clock=clock)
    stream.started()
    pause = threading.Event()
    with stream.loading():
        for _ in range(1000):  # at most about 10 s, normally a few hundredths
            if len(readings) >= 3:  # two beats
                break
            pause.wait(0.01)
    stream.emit({"event": "listing"})
    pause.wait(0.05)  # a stray beat would print in this time
    events = _lines(capsys.readouterr().out)
    names = [event["event"] for event in events]
    assert names[0] == "started"
    assert names[-1] == "listing"
    assert set(names[1:-1]) == {"loading"} and len(names[1:-1]) >= 2
    assert events[1] == {"schema": PROGRESS_SCHEMA, "event": "loading", "elapsed_s": 7.0}
