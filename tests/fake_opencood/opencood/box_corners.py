# SPDX-License-Identifier: Apache-2.0
"""The eight corners of an upright box.

This is Coperceive's own geometry, written from a plain description of the box (its centre,
its three sizes, one turn about the vertical axis) and of the corner order.
Standard library only; runs on Python 3.7.
"""

from __future__ import annotations

import math
from collections.abc import Sequence


def box_corners(
    center: Sequence[float], size_lwh: Sequence[float], yaw_deg: float
) -> list[list[float]]:
    """Return the corners as eight ``[x, y, z]`` lists: the lower four, then the upper four.

    Each four start at the front right corner and go counter-clockwise seen from above:
    front right, front left, rear left, rear right. ``yaw_deg`` turns the box
    counter-clockwise about the upward z axis.
    """
    x, y, z = (float(value) for value in center)
    half_length, half_width, half_height = (float(value) / 2 for value in size_lwh)

    # The turned box has its own two ground directions, each one unit long:
    # forward = (cos, sin), and left = forward turned by another 90 degrees = (-sin, cos).
    # Walking half a length along one and half a width along the other reaches a corner.
    yaw = math.radians(yaw_deg)
    ahead_x, ahead_y = half_length * math.cos(yaw), half_length * math.sin(yaw)
    left_x, left_y = -half_width * math.sin(yaw), half_width * math.cos(yaw)

    outline = [
        (x + ahead_x - left_x, y + ahead_y - left_y),  # front right
        (x + ahead_x + left_x, y + ahead_y + left_y),  # front left
        (x - ahead_x + left_x, y - ahead_y + left_y),  # rear left
        (x - ahead_x - left_x, y - ahead_y - left_y),  # rear right
    ]
    return [[px, py, level] for level in (z - half_height, z + half_height) for px, py in outline]
