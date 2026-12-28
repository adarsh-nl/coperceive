# SPDX-License-Identifier: Apache-2.0
# pyright: reportUnknownMemberType=false
"""The plot of accuracy against bytes per frame, drawn from the communication-budget document.

Every point has a number and, for features, its bit width beside it; the key under the plot
names the run, what was sent and the width for each number. The marker's shape is the payload,
its colour the checkpoint and a hollow marker a run with a fault spec, so nothing rests on
colour alone. A line joins only the runs the document lists in ``lines``.
"""

from __future__ import annotations

import itertools
import math
import textwrap
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from coperceive.comparison_figure import plain
from coperceive.plot_style import series_color

if TYPE_CHECKING:
    from matplotlib.axes import Axes
    from matplotlib.figure import Figure

LOG_RATIO = 10.0  # the x axis is logarithmic when the means span at least this factor
NAME_LIMIT = 60
_INK = "#222222"
_MARKERS = {"features": "o", "boxes": "s", "raw_points": "^", "none": "D"}
_STYLES = ("-", "--", "-.", ":")
_FONT = 8.0
_SIDES = ((0, 1), (0, -1), (1, 0), (-1, 0), (1, 1), (1, -1), (-1, 1), (-1, -1))
_LEADER = {"arrowstyle": "-", "linewidth": 0.5, "color": _INK, "shrinkA": 0, "shrinkB": 3}
_Box = tuple[float, float, float, float]  # left, bottom, right, top, in points


@dataclass(frozen=True)
class BudgetPoint:
    """One run: ``number`` is its place in the table, ``key`` its line in the key."""

    run_id: str
    number: int
    payload: str
    bits: int | None
    bytes_per_frame: float
    accuracy: float
    checkpoint: str
    faulted: bool
    key: str


@dataclass(frozen=True)
class BudgetPlot:
    points: tuple[BudgetPoint, ...]
    lines: tuple[tuple[str, ...], ...]  # run ids, in drawing order
    ylabel: str
    note: str


@dataclass(frozen=True)
class XAxis:
    """Where bytes go on the x axis. On a logarithmic axis 0 has no place: it gets one of its
    own, ``zero``, left of a dashed line at ``divider``."""

    log: bool
    ticks: tuple[tuple[float, str], ...]
    limits: tuple[float, float]
    zero: float | None = None
    divider: float | None = None

    def place(self, value: float) -> float:
        return self.zero if self.zero is not None and value == 0 else value


def one_line(text: str) -> str:
    """``text`` with every character that does not print replaced, line breaks among them."""
    return "".join(char if char.isprintable() else "\N{REPLACEMENT CHARACTER}" for char in text)


def shown_name(text: str) -> str:
    """``text`` for a figure, without the middle of a long name. The table has all of it."""
    clean = one_line(text)
    if len(clean) > NAME_LIMIT:
        half = (NAME_LIMIT - 3) // 2
        clean = f"{clean[:half]}...{clean[-half:]}"
    return plain(clean)


def bytes_text(value: float) -> str:
    """``value`` in B, kB (1000 bytes), MB, GB or TB."""
    for unit, size in (("TB", 1e12), ("GB", 1e9), ("MB", 1e6), ("kB", 1e3)):
        if value >= size:
            return f"{value / size:g} {unit}"
    return f"{value:g} B"


def x_axis(values: Sequence[float]) -> XAxis:
    """The axis for these mean byte counts: logarithmic when they span a factor of 10."""
    positive = [value for value in values if value > 0]
    if not positive or max(positive) < LOG_RATIO * min(positive):
        top = max(positive, default=1.0)
        unit = 10.0 ** math.floor(math.log10(top))
        step = next(unit * part for part in (0.2, 0.5, 1, 2) if top <= 6 * unit * part)
        ticks = tuple((step * i, bytes_text(step * i)) for i in range(int(top / step) + 1))
        return XAxis(False, ticks, (-0.05 * top, 1.1 * top))
    low = math.floor(math.log10(min(positive)))
    high = max(math.ceil(math.log10(max(positive))), low + 1)
    every = math.ceil((high - low) / 8)
    ticks = tuple((10.0**e, bytes_text(10.0**e)) for e in range(low, high + 1, every))
    limits = (10.0 ** (low - 0.1), 10.0 ** (high + 0.1))
    if len(positive) == len(values):
        return XAxis(True, ticks, limits)
    zero = 10.0 ** (low - 0.6)
    return XAxis(
        True, ((zero, "0 B"), *ticks), (10.0 ** (low - 0.9), limits[1]), zero, 10.0 ** (low - 0.3)
    )


def draw_budget(figure: Figure, axes: Axes, plot: BudgetPlot) -> None:
    """Draw ``plot`` on ``axes`` with its key under the axes."""
    from matplotlib.lines import Line2D

    figure.set_size_inches(6.8, 4.2)
    axis = x_axis([point.bytes_per_frame for point in plot.points])
    places = {
        point.run_id: (axis.place(point.bytes_per_frame), point.accuracy) for point in plot.points
    }
    checkpoints = list(dict.fromkeys(point.checkpoint for point in plot.points))
    colors = {name: series_color(index) for index, name in enumerate(checkpoints)}
    color_of = {point.run_id: colors[point.checkpoint] for point in plot.points}
    if axis.log:
        axes.set_xscale("log")
    label = "Mean bytes per frame sent to the receiver"
    label += " (log scale; 1 kB = 1000 bytes)" if axis.log else " (1 kB = 1000 bytes)"
    if axis.divider is not None:
        axes.axvline(axis.divider, color=_INK, linewidth=0.8, linestyle=(0, (4, 3)))
        label += "\n0 has no place on a log scale: left of the dashed line, 0 bytes were sent"
    axes.set_xticks([tick for tick, _text in axis.ticks], [text for _tick, text in axis.ticks])
    axes.set_xticks([], minor=True)
    axes.set_xlim(*axis.limits)
    heights = [point.accuracy for point in plot.points]
    margin = max(0.03, 0.15 * (max(heights) - min(heights)))
    axes.set_ylim(min(heights) - margin, max(heights) + margin)
    axes.set_xlabel(label)
    axes.set_ylabel(plain(plot.ylabel))
    axes.grid(True, linewidth=0.4, color="#cccccc")
    axes.set_axisbelow(True)
    for index, line in enumerate(plot.lines):
        xs, ys = zip(*(places[run_id] for run_id in line), strict=True)
        style = _STYLES[index % len(_STYLES)]
        axes.plot(xs, ys, color=color_of[line[0]], linewidth=1.4, linestyle=style, zorder=2)
    handles: list[Line2D] = []
    for point in plot.points:
        color = color_of[point.run_id]
        look = {
            "color": color,
            "marker": _MARKERS[point.payload],
            "markersize": 6.5,
            "markeredgecolor": color if point.faulted else _INK,
            "markerfacecolor": "white" if point.faulted else color,
            "markeredgewidth": 1.4 if point.faulted else 0.7,
            "linestyle": "none",
        }
        x, y = places[point.run_id]
        axes.plot([x], [y], zorder=3, **look)  # pyright: ignore[reportArgumentType]
        handles.append(Line2D([], [], **look))  # pyright: ignore[reportArgumentType]
    figure.tight_layout()
    strokes = [[places[run_id] for run_id in line] for line in plot.lines]
    if axis.divider is not None:
        strokes.append([(axis.divider, height) for height in axes.get_ylim()])
    _label_points(figure, axes, plot.points, places, strokes)
    figure.legend(
        handles,
        [f"{point.number}  {point.key}" for point in plot.points],
        title="\n".join(textwrap.wrap(plain(plot.note), 92)),
        loc="upper left",
        bbox_to_anchor=(0.03, 0.0),
        frameon=False,
        fontsize=_FONT,
        title_fontsize=_FONT,
        alignment="left",
    )


def point_label(point: BudgetPoint) -> str:
    """The text beside the marker: the number in the key and, for features, the width."""
    return f"{point.number}" if point.bits is None else f"{point.number} ({point.bits} bit)"


def _label_points(
    figure: Figure,
    axes: Axes,
    points: Sequence[BudgetPoint],
    places: Mapping[str, tuple[float, float]],
    strokes: Sequence[Sequence[tuple[float, float]]],
) -> None:
    """Put each label at the first free place around its point: not over a marker, not over
    another label, inside the axes and not on one of the lines ``strokes`` (which are given as
    ``places`` are); where every such place is on a line, the first of them. Further out, a
    thin line leads back to the point."""
    scale = 72.0 / figure.dpi

    def on_page(place: tuple[float, float]) -> tuple[float, float]:
        x, y = axes.transData.transform(place)
        return float(x) * scale, float(y) * scale

    centres = [on_page(places[point.run_id]) for point in points]
    segments = [ends for stroke in strokes for ends in itertools.pairwise(map(on_page, stroke))]
    frame = [value * scale for value in axes.bbox.extents]
    taken: list[_Box] = [(x - 4.5, y - 4.5, x + 4.5, y + 4.5) for x, y in centres]
    for point, (x, y) in zip(points, centres, strict=True):
        text = point_label(point)
        width, height = 0.62 * _FONT * len(text), 1.1 * _FONT
        choices = [
            (
                {-1: -reach - width, 0: -width / 2, 1: reach}[across],
                {-1: -reach - height, 0: -height / 2, 1: reach}[up],
            )
            for reach in (6.0, 16.0, 28.0, 42.0)
            for across, up in _SIDES
        ]
        boxes = [(x + dx, y + dy, x + dx + width, y + dy + height) for dx, dy in choices]
        inside = [
            frame[0] <= b[0] and frame[1] <= b[1] and b[2] <= frame[2] and b[3] <= frame[3]
            for b in boxes
        ]
        free = [i for i, box in enumerate(boxes) if inside[i] and _clear(box, taken)]
        off_lines = [i for i in free if not any(_touches(boxes[i], *ends) for ends in segments)]
        chosen = (off_lines or free or [0])[0]
        taken.append(boxes[chosen])
        axes.annotate(
            text,
            places[point.run_id],
            xytext=choices[chosen],
            textcoords="offset points",
            fontsize=_FONT,
            ha="left",
            va="bottom",
            zorder=4,
            arrowprops=_LEADER if chosen >= len(_SIDES) else None,
        )


def _clear(box: _Box, taken: Sequence[_Box]) -> bool:
    left, bottom, right, top = box
    return all(right <= o[0] or left >= o[2] or top <= o[1] or bottom >= o[3] for o in taken)


def _touches(box: _Box, start: tuple[float, float], end: tuple[float, float]) -> bool:
    """Whether the straight line from ``start`` to ``end`` comes within a point of ``box``."""
    enter, leave = 0.0, 1.0
    for axis in (0, 1):
        low, high = box[axis] - 1.0, box[axis + 2] + 1.0
        step = end[axis] - start[axis]
        if step == 0:
            if not low <= start[axis] <= high:
                return False
            continue
        near, far = sorted(((low - start[axis]) / step, (high - start[axis]) / step))
        enter, leave = max(enter, near), min(leave, far)
    return enter <= leave
