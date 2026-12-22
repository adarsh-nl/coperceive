# SPDX-License-Identifier: Apache-2.0
"""The id rows behind the viewer's "link to a place" parser.

``web/src/viewer/viewLocation.ts`` drops a scene id or a run id from the viewer's hash
unless it passes the server's own rule for that id. One committed file,
``tests/fixtures/view_location/ids.json``, holds both sides to the same rows: this module
holds its ``server_scene`` and ``server_run`` columns to what the server does, and
``web/src/viewer/viewLocation.test.ts`` holds ``isSceneId`` and ``isRunId`` to its
``link_scene`` and ``link_run`` columns. The link rule may be stricter than the server
(hidden names, control characters in a scene id), never looser.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import cast

from coperceive.app.server import _scene_dir  # pyright: ignore[reportPrivateUsage]
from coperceive.evaluation.predictions import PredictionError, check_run_id
from fastapi import HTTPException

FIXTURE = Path(__file__).parent / "fixtures" / "view_location" / "ids.json"


def _rows() -> list[dict[str, object]]:
    document = cast(dict[str, object], json.loads(FIXTURE.read_text(encoding="utf-8")))
    return cast(list[dict[str, object]], document["rows"])


def _scene_route_accepts(root: Path, value: str) -> bool:
    """Whether the scene routes take the id: any answer but 400 (a missing scene is 404)."""
    try:
        _scene_dir(root, value)
    except HTTPException as error:
        return error.status_code != 400
    return True


def _run_rule_accepts(value: str) -> bool:
    try:
        check_run_id(value)
    except PredictionError:
        return False
    return True


def test_the_server_columns_are_what_the_server_does(tmp_path: Path) -> None:
    wrong: list[str] = []
    for row in _rows():
        value = cast(str, row["value"])
        if row["server_scene"] is not None:
            got = _scene_route_accepts(tmp_path, value)
            if got is not row["server_scene"]:
                wrong.append(f"server_scene of {value!r} is {got}")
        got = _run_rule_accepts(value)
        if got is not row["server_run"]:
            wrong.append(f"server_run of {value!r} is {got}")
    assert wrong == []


def test_the_link_rule_is_never_looser_than_the_server() -> None:
    rows = _rows()
    assert len(rows) >= 20
    looser = [
        row["value"]
        for row in rows
        if (row["link_scene"] is True and row["server_scene"] is False)
        or (row["link_run"] is True and row["server_run"] is False)
    ]
    assert looser == []
    for row in rows:
        assert isinstance(row["link_scene"], bool) and isinstance(row["link_run"], bool), row
