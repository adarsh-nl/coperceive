# SPDX-License-Identifier: Apache-2.0
"""Where the parts of the two-run figure go: its panels, its letters and its names.

Plain numbers in and out, no drawing: :func:`coperceive.plot.render_bev_pair` draws. Page
lengths are in inches, lengths inside a panel in points from its lower left corner.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
import numpy.typing as npt

Floats = npt.NDArray[np.float64]
Point = tuple[float, float]
Bounds = tuple[float, float, float, float]
"""West, east, south and north, or left, right, bottom and top."""

PAGE_WIDTH_IN = 10.0
PAGE_HEIGHT_IN = 13.0
"""The page is always this wide and never higher than this: scaled to a text width of 7 in it
is at most 9.1 in high, which a paper page holds with a caption."""

LEFT_IN = 0.7
BESIDE_IN = 4.15
SECOND_LEFT_IN = 5.6
STACKED_IN = 9.05
LOWEST_IN = 2.0
_MARGIN_IN = 0.3  # between a side of the panel and the window: room for a letter
_LEAST_SPAN_M = 20.0
_STACK_GAIN = 1.25


@dataclass(frozen=True)
class Panels:
    """Two panels of one size and one extent, side by side or run A above run B."""

    stacked: bool
    left_in: tuple[float, float]
    width_in: float
    height_in: float
    bounds: Bounds

    def points(self, at: Point) -> Point:
        """A place in metres as points from the panel's lower left corner."""
        scale = 72.0 * self.width_in / (self.bounds[1] - self.bounds[0])
        return ((at[0] - self.bounds[0]) * scale, (at[1] - self.bounds[2]) * scale)


def arrange_panels(window: Sequence[Point], room_in: float, row_in: float) -> Panels:
    """The arrangement that draws ``window`` (places in metres) largest.

    ``room_in`` is the height the page has left for panels, ``row_in`` what a second row of
    them takes for its title and axis. Side by side is kept unless stacking enlarges the
    boxes by a quarter, because two panels in one row compare more easily.
    """
    xs, ys = [at[0] for at in window], [at[1] for at in window]
    wide = max(max(xs) - min(xs), _LEAST_SPAN_M)
    high = max(max(ys) - min(ys), _LEAST_SPAN_M)
    edges = 2.0 * _MARGIN_IN

    def inches_per_metre(width: float, tallest: float) -> float:
        return min((width - edges) / wide, (tallest - edges) / high)

    each = (room_in - row_in) / 2.0
    beside = inches_per_metre(BESIDE_IN, room_in)
    above = inches_per_metre(STACKED_IN, each)
    stacked = above > _STACK_GAIN * beside
    scale, width, tallest = (above, STACKED_IN, each) if stacked else (beside, BESIDE_IN, room_in)
    height = min(tallest, max(LOWEST_IN, high * scale + edges))
    x, y = (min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0
    half, up = width / scale / 2.0, height / scale / 2.0
    left = (LEFT_IN, LEFT_IN if stacked else SECOND_LEFT_IN)
    return Panels(stacked, left, width, height, (x - half, x + half, y - up, y + up))


@dataclass(frozen=True)
class Label:
    """A text to place at a shape: its size around its middle, and the shape's outline.

    ``inside`` allows the middle of the shape itself, when the text fits there.
    """

    width: float
    above: float
    below: float
    ring: tuple[Point, ...]
    inside: bool = False


@dataclass(frozen=True)
class Place:
    """The middle of a placed text. ``moved`` when it is not next to its shape any more."""

    at: Point
    rect: Bounds
    moved: bool


def rect_of(ring: Sequence[Point]) -> Bounds:
    xs, ys = [at[0] for at in ring], [at[1] for at in ring]
    return (min(xs), max(xs), min(ys), max(ys))


def place_labels(
    labels: Sequence[Label], taken: Sequence[Bounds], shapes: Sequence[Bounds], panel: Bounds
) -> list[Place]:
    """A place for each label, off the other labels, ``taken`` and ``shapes`` where it can be.

    Each label tries the middle of its shape, then the eight places around it at three
    distances, and takes the one that covers least: another text weighs most, then a shape,
    then the distance. All are placed in order and then twice more, now against all others.
    Where every place is occupied the least covered one is taken: a label is never left out.
    """
    options = [_candidates(label, panel) for label in labels]
    chosen: list[int | None] = [None] * len(labels)
    for _round in range(3):
        for index, (rects, order, _near) in enumerate(options):
            others = [
                options[other][0][pick]
                for other, pick in enumerate(chosen)
                if pick is not None and other != index
            ]
            texts = np.array([*taken, *others], dtype=np.float64).reshape(-1, 4)
            own = rect_of(labels[index].ring)
            rest = np.array([s for s in shapes if s != own], dtype=np.float64).reshape(-1, 4)
            cost = order + 50.0 * _covered(rects, texts) + 5.0 * _covered(rects, rest)
            chosen[index] = int(cost.argmin())
    places: list[Place] = []
    for (rects, _order, near), label, pick in zip(options, labels, chosen, strict=True):
        left, right, bottom, top = (float(value) for value in rects[pick or 0])
        middle = ((left + right) / 2.0, bottom + label.below)
        places.append(Place(middle, (left, right, bottom, top), (pick or 0) >= near))
    return places


def _covered(rects: Floats, others: Floats) -> Floats:
    """Per rectangle, one for each other it touches, and the share of it they cover."""
    wide = np.minimum(rects[:, None, 1], others[None, :, 1]) - np.maximum(
        rects[:, None, 0], others[None, :, 0]
    )
    high = np.minimum(rects[:, None, 3], others[None, :, 3]) - np.maximum(
        rects[:, None, 2], others[None, :, 2]
    )
    shared = np.maximum(wide, 0.0) * np.maximum(high, 0.0)
    own = (rects[:, 1] - rects[:, 0]) * (rects[:, 3] - rects[:, 2])
    return (shared > 0.0).sum(axis=1) + shared.sum(axis=1) / own


def _candidates(label: Label, panel: Bounds) -> tuple[Floats, Floats, int]:
    """The rectangles to try, what each costs by itself, and how many of them, the first
    ones, are next to the shape. A place over a side of the panel is moved into it."""
    left, right, bottom, top = rect_of(label.ring)
    x, y = (left + right) / 2.0, (bottom + top) / 2.0
    half = label.width / 2.0
    middles = [(x, y)] if label.inside and _holds(label, (x, y)) else []
    near = len(middles) + 8
    for gap in (1.5, 9.0, 17.0):
        west, east = left - gap - half, right + gap + half
        south, north = bottom - gap - label.above, top + gap + label.below
        middles += [(x, north), (x, south), (east, y), (west, y)]
        middles += [(east, north), (west, north), (east, south), (west, south)]
    rects: list[Bounds] = []
    for across, up in middles:
        across = min(max(across, panel[0] + half), panel[1] - half)
        up = min(max(up, panel[2] + label.below), panel[3] - label.above)
        rects.append((across - half, across + half, up - label.below, up + label.above))
    order = 0.3 * np.arange(len(rects), dtype=np.float64)
    return np.array(rects, dtype=np.float64), order, near


def _holds(label: Label, middle: Point) -> bool:
    """Whether the text, set at ``middle``, lies within the outline (convex, either winding)."""
    x, y = middle
    corners = [
        (x + side * label.width / 2.0, y + up)
        for side in (-1.0, 1.0)
        for up in (label.above, -label.below)
    ]
    turns = [
        (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)
        for (ax, ay), (bx, by) in zip(label.ring, (*label.ring[1:], label.ring[0]), strict=True)
        for cx, cy in corners
    ]
    return min(turns) > 0.0 or max(turns) < 0.0
