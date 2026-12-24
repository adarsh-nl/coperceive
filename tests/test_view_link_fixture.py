# SPDX-License-Identifier: Apache-2.0
"""The vectors behind shared links (``coperceive://open?...``).

One committed file, ``tests/fixtures/view_location/links.json``, lists links that are read,
with the place each names, and links that are refused. The viewer's builder and reader
(``web/src/viewer/viewLink.test.ts``) and the desktop shell's reader
(``src-tauri/tests/view_links.rs``) are held to it. This module is the third reader: a short
reference written from the documented rules (``docs/guides/links.md``), with the server's
own check for a run id. It must agree with every row, so the file cannot drift towards what
one implementation happens to do. Its id rules are held to the rows of ``ids.json`` beside
it, which ``tests/test_view_location_fixture.py`` holds to the server: a link that is read
never names an id the server would refuse.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections import Counter
from pathlib import Path
from typing import cast
from urllib.parse import quote, unquote_to_bytes

from coperceive.evaluation.predictions import PredictionError, check_run_id

FIXTURE = Path(__file__).parent / "fixtures" / "view_location" / "links.json"
IDS = FIXTURE.with_name("ids.json")
PREFIX = "coperceive://open?"
KEYS = (
    "scene",
    "time_us",
    "predictions",
    "output",
    "compare",
    "viewpoint",
    "color_by",
    "camera",
)
VIEWPOINTS = ("orbit", "bird", "chase", "drone", "camera")
COLOR_BY = ("agent", "class", "seen")
REASONS = {
    "too_long",
    "not_a_link",
    "characters",
    "shape",
    "unknown_key",
    "repeated_key",
    "key_order",
    "value",
    "no_scene",
}
MAX_LINK = 512
MAX_TIME_US = 2**53 - 1
MAX_ID_UNITS = 255
# The rows of each list, counted: in all, and the refused ones for each word of the log.
ACCEPTED_ROWS = 32
REFUSED_ROWS = {
    "characters": 25,
    "key_order": 6,
    "no_scene": 3,
    "not_a_link": 17,
    "repeated_key": 5,
    "shape": 6,
    "too_long": 3,
    "unknown_key": 18,
    "value": 72,
}

Place = dict[str, str | int]


def _vectors() -> dict[str, list[dict[str, object]]]:
    document = cast(dict[str, object], json.loads(FIXTURE.read_text(encoding="utf-8")))
    return {
        "accepted": cast(list[dict[str, object]], document["accepted"]),
        "refused": cast(list[dict[str, object]], document["refused"]),
    }


def _units(text: str) -> int:
    """Length as the viewer counts it: UTF-16 code units."""
    return len(text.encode("utf-16-le")) // 2


def _run_id(value: str) -> bool:
    try:
        check_run_id(value)
    except PredictionError:
        return False
    return _units(value) <= MAX_ID_UNITS


def _scene_id(value: str) -> bool:
    """A run id the scene routes also take: no ``..``, not an unfinished scene folder."""
    return _run_id(value) and ".." not in value and not value.endswith(".partial")


def _output_key(value: str) -> bool:
    plain = not any(unicodedata.category(char) == "Cc" for char in value)
    return "|" in value and plain and _units(value) <= 2 * MAX_ID_UNITS + 1


def _camera_key(value: str) -> bool:
    """``agent_id/sensor_id`` with both parts there, as the viewer's ``cameraKey`` builds it."""
    plain = not any(unicodedata.category(char) == "Cc" for char in value)
    slash = value.find("/")
    return 0 < slash < len(value) - 1 and plain and _units(value) <= 2 * MAX_ID_UNITS + 1


def _written(place: Place) -> str:
    """The link of a place: the keys in their order, everything but ``A-Za-z0-9-_.~`` escaped."""
    parts = [
        f"{key}={place[key]}" if key == "time_us" else f"{key}={quote(str(place[key]), safe='')}"
        for key in KEYS
        if key in place
    ]
    return PREFIX + "&".join(parts)


def _viewpoint(value: str) -> bool:
    return value in VIEWPOINTS


def _color_by(value: str) -> bool:
    return value in COLOR_BY


RULES = {
    "scene": _scene_id,
    "output": _output_key,
    "predictions": _run_id,
    "compare": _run_id,
    "viewpoint": _viewpoint,
    "color_by": _color_by,
    "camera": _camera_key,
}


def _read(link: str) -> Place | None:
    """The place a link names, or None. Lenient in how it splits and decodes, strict in the
    end: the link must be exactly what ``_written`` gives for the place, and a camera is
    named only for the Camera viewpoint."""
    if len(link.encode("utf-8")) > MAX_LINK or not link.startswith(PREFIX):
        return None
    place: Place = {}
    for part in link[len(PREFIX) :].split("&"):
        key, _, value = part.partition("=")
        if key not in KEYS or key in place:
            return None
        if key == "time_us":
            if not re.fullmatch(r"0|[1-9][0-9]{0,15}", value) or int(value) > MAX_TIME_US:
                return None
            place[key] = int(value)
            continue
        try:
            text = unquote_to_bytes(value).decode("utf-8")
        except UnicodeDecodeError:
            return None
        if not RULES[key](text):
            return None
        place[key] = text
    if "scene" not in place or _written(place) != link:
        return None
    if "camera" in place and place.get("viewpoint") != "camera":
        return None
    return place


def test_no_row_of_the_vectors_is_missing() -> None:
    """A row that is removed from the file fails here, in the web test and in the desktop
    shell's test: each holds its own numbers, and all three hold the file's ``counts`` table."""
    document = cast(dict[str, object], json.loads(FIXTURE.read_text(encoding="utf-8")))
    vectors = _vectors()
    assert len(vectors["accepted"]) == ACCEPTED_ROWS
    assert len(vectors["refused"]) == sum(REFUSED_ROWS.values()) == 155
    found = Counter(cast(str, row["reason"]) for row in vectors["refused"])
    assert dict(found) == REFUSED_ROWS
    assert set(REFUSED_ROWS) == REASONS
    assert document["counts"] == {"accepted": ACCEPTED_ROWS, "refused": REFUSED_ROWS}


def test_every_accepted_link_is_read_as_its_place_and_written_back() -> None:
    rows = _vectors()["accepted"]
    wrong: list[str] = []
    for row in rows:
        link = cast(str, row["link"])
        place = cast(Place, row["place"])
        if _read(link) != place:
            wrong.append(f"read {link!r}: {_read(link)!r}")
        if _written(place) != link:
            wrong.append(f"written {place!r}: {_written(place)!r}")
        if set(place) - set(KEYS) or "scene" not in place:
            wrong.append(f"keys of {place!r}")
    assert wrong == []


def test_every_refused_link_is_refused_by_the_reference_reader_too() -> None:
    rows = _vectors()["refused"]
    read = [row["link"] for row in rows if _read(cast(str, row["link"])) is not None]
    assert read == []
    assert {row["reason"] for row in rows} == REASONS
    assert all(isinstance(row["why"], str) and row["why"] for row in rows)


def test_the_reference_id_rules_are_the_rows_the_server_is_held_to() -> None:
    document = cast(dict[str, object], json.loads(IDS.read_text(encoding="utf-8")))
    rows = cast(list[dict[str, object]], document["rows"])
    assert len(rows) >= 20
    wrong: list[str] = []
    for row in rows:
        value = cast(str, row["value"])
        if _scene_id(value) is not row["link_scene"]:
            wrong.append(f"scene rule for {value!r}")
        if _run_id(value) is not row["link_run"]:
            wrong.append(f"run rule for {value!r}")
    assert wrong == []


def test_the_vectors_cover_what_a_link_must_never_carry() -> None:
    """A file path, a server, a command, credentials, a port, a fragment, an unknown or
    repeated key, a control character and over-long text each have a refused row."""
    refused = [cast(str, row["link"]) for row in _vectors()["refused"]]
    needles = (
        "file:///",
        "login.example.edu",
        "user:secret@",
        "open:8080",
        "#",
        "command=",
        "server=",
        "path=",
        "token=",
        "view=",
        "scene=a&scene=b",
        "%2F",
        "%5C",
        "%00",
        "%0A",
        "\n",
        "\x00",
        "+",
        " ",
    )
    missing = [needle for needle in needles if not any(needle in link for link in refused)]
    assert missing == []
    assert any(len(link) == MAX_LINK + 1 for link in refused)
    assert any(len(cast(str, row["link"])) == MAX_LINK for row in _vectors()["accepted"])
    # No row of this file names a real machine, account or folder.
    text = FIXTURE.read_text(encoding="utf-8")
    assert "/home/" not in text and "/Users/" not in text
