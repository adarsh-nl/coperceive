# SPDX-License-Identifier: Apache-2.0
"""The box corners used by the OpenCOOD stand-in, against values worked out by hand."""

from __future__ import annotations

import math

from tests.fake_opencood.opencood.box_corners import box_corners

# One box for all tests. Half sizes: 2 forward, 1 to the side, 0.75 up.
CENTER = (10.0, 20.0, 3.0)
SIZE_LWH = (4.0, 2.0, 1.5)


def _assert_close(actual: list[list[float]], expected: list[list[float]]) -> None:
    assert len(actual) == len(expected)
    for got, want in zip(actual, expected, strict=True):
        assert len(got) == len(want) == 3
        assert math.dist(got, want) < 1e-9, f"{got} is not {want}"


def test_unturned_box() -> None:
    # Forward is +x and right is -y.
    # Front x = 10 + 2 = 12, rear x = 10 - 2 = 8.
    # Right y = 20 - 1 = 19, left y = 20 + 1 = 21.
    # Lower z = 3 - 0.75 = 2.25, upper z = 3 + 0.75 = 3.75.
    _assert_close(
        box_corners(CENTER, SIZE_LWH, 0.0),
        [
            [12.0, 19.0, 2.25],  # front right
            [12.0, 21.0, 2.25],  # front left
            [8.0, 21.0, 2.25],  # rear left
            [8.0, 19.0, 2.25],  # rear right
            [12.0, 19.0, 3.75],
            [12.0, 21.0, 3.75],
            [8.0, 21.0, 3.75],
            [8.0, 19.0, 3.75],
        ],
    )


def test_box_turned_by_90_degrees() -> None:
    # A quarter turn counter-clockwise: forward is now +y and right is now +x.
    # Front y = 20 + 2 = 22, rear y = 20 - 2 = 18.
    # Right x = 10 + 1 = 11, left x = 10 - 1 = 9. The heights do not change.
    _assert_close(
        box_corners(CENTER, SIZE_LWH, 90.0),
        [
            [11.0, 22.0, 2.25],  # front right
            [9.0, 22.0, 2.25],  # front left
            [9.0, 18.0, 2.25],  # rear left
            [11.0, 18.0, 2.25],  # rear right
            [11.0, 22.0, 3.75],
            [9.0, 22.0, 3.75],
            [9.0, 18.0, 3.75],
            [11.0, 18.0, 3.75],
        ],
    )


def test_box_turned_by_30_degrees() -> None:
    corners = box_corners(CENTER, SIZE_LWH, 30.0)
    assert len(corners) == 8
    lower, upper = corners[:4], corners[4:]

    # The corners lie evenly around the centre, so their mean is the centre.
    mean = [sum(corner[axis] for corner in corners) / 8 for axis in range(3)]
    assert math.dist(mean, CENTER) < 1e-9

    # Lower four first: z = 3 - 0.75 = 2.25, then z = 3 + 0.75 = 3.75.
    assert all(math.isclose(corner[2], 2.25) for corner in lower)
    assert all(math.isclose(corner[2], 3.75) for corner in upper)

    for four in (lower, upper):
        # Front edge, left side, rear edge, right side: width, length, width, length.
        edges = [math.dist(four[i], four[(i + 1) % 4]) for i in range(4)]
        assert all(
            math.isclose(edge, size) for edge, size in zip(edges, (2.0, 4.0, 2.0, 4.0), strict=True)
        )

        # Counter-clockwise means a left turn at every corner. The cross product of the edge
        # that arrives and the edge that leaves is then positive. They meet at a right angle,
        # so it equals width * length = 2 * 4 = 8.
        for i in range(4):
            before, here, after = four[i - 1], four[i], four[(i + 1) % 4]
            arrive = (here[0] - before[0], here[1] - before[1])
            leave = (after[0] - here[0], after[1] - here[1])
            assert math.isclose(arrive[0] * leave[1] - arrive[1] * leave[0], 8.0)

        # The middle of the front edge is half a length from the centre, 30 degrees to the left
        # of +x: (10 + 2 * cos 30, 20 + 2 * sin 30) = (10 + sqrt(3), 21).
        assert math.isclose((four[0][0] + four[1][0]) / 2, 10.0 + math.sqrt(3.0))
        assert math.isclose((four[0][1] + four[1][1]) / 2, 21.0)

    # Each upper corner stands straight above its lower one, one height (1.5) away.
    for low, high in zip(lower, upper, strict=True):
        assert math.isclose(math.dist(low, high), 1.5)
        assert math.isclose(high[2] - low[2], 1.5)


def test_result_is_lists_of_plain_floats() -> None:
    # Whole numbers go in; lists of floats must still come out.
    corners = box_corners((1, 2, 3), (4, 2, 2), 0)
    assert type(corners) is list
    assert len(corners) == 8
    for corner in corners:
        assert type(corner) is list
        assert [type(value) for value in corner] == [float, float, float]
