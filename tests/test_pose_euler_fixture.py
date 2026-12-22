# SPDX-License-Identifier: Apache-2.0
"""The round-trip fixture behind the viewer's quaternion to roll, pitch, yaw function.

``web/src/viewer/poseEuler.ts`` must agree with ``coperceive/se3.py``. ``se3.py`` only
builds a rotation from angles (``SE3.from_rpy_deg``); it has no function back to angles.
So the parity is a round trip over one committed file,
``tests/fixtures/pose_euler/rpy_round_trip.json``: this module holds the file's
quaternions to what ``from_rpy_deg`` builds from the file's angles, and
``web/src/viewer/poseEuler.test.ts`` holds the TypeScript function to recovering those
angles from those quaternions within 1e-6 rad.

When ``from_rpy_deg`` changes, the failure message below is the new content of ``poses``.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import cast

import pytest
from coperceive.se3 import SE3

FIXTURE = Path(__file__).parent / "fixtures" / "pose_euler" / "rpy_round_trip.json"
# Float noise between maths libraries; far below the 1e-6 rad the web test allows.
TOLERANCE = 1e-12


def _rows() -> list[dict[str, list[float]]]:
    document = cast(dict[str, object], json.loads(FIXTURE.read_text(encoding="utf-8")))
    return cast(list[dict[str, list[float]]], document["poses"])


def test_the_fixture_quaternions_are_what_from_rpy_deg_builds() -> None:
    rows = _rows()
    rebuilt: list[dict[str, list[float]]] = []
    stale: list[int] = []
    for index, row in enumerate(rows):
        roll, pitch, yaw = row["rpy_deg"]
        pose = SE3.from_rpy_deg(roll, pitch, yaw)
        quat = [pose.qw, pose.qx, pose.qy, pose.qz]
        rebuilt.append({"rpy_deg": row["rpy_deg"], "quat_wxyz": quat})
        have = row["quat_wxyz"]
        worst = max((abs(a - b) for a, b in zip(have, quat, strict=False)), default=0.0)
        if len(have) != 4 or worst > TOLERANCE:
            stale.append(index)
    if stale:
        lines = ",\n".join("    " + json.dumps(row) for row in rebuilt)
        pytest.fail(
            f"poses {stale} of {FIXTURE.name} are not what SE3.from_rpy_deg builds. "
            f'"poses" should be:\n[\n{lines}\n  ]'
        )


def test_the_fixture_has_twenty_poses_that_cover_every_sign_and_stay_off_gimbal_lock() -> None:
    rows = _rows()
    assert len(rows) == 20
    for axis, name in enumerate(("roll", "pitch", "yaw")):
        values = [row["rpy_deg"][axis] for row in rows]
        assert min(values) < 0 < max(values), name
    # Away from pitch = +-90 degrees the three angles of a rotation are unique, so the
    # web test can compare angle by angle. (Gimbal lock has its own cases there.)
    assert all(abs(row["rpy_deg"][1]) <= 85 for row in rows)
    assert all(-180 < row["rpy_deg"][axis] <= 180 for row in rows for axis in (0, 2))
    for row in rows:
        assert math.isclose(math.hypot(*row["quat_wxyz"]), 1.0, abs_tol=1e-12), row
