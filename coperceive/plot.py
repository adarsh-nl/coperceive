# SPDX-License-Identifier: Apache-2.0
# pyright: reportUnknownMemberType=false
"""Matplotlib figures for one recorded sample.

The bird's-eye figure uses the scene world: east is +X and points right,
north is +Y and points up. That is the same axis the HD map is aligned to.
The camera figure draws the stored image and projects boxes and lidar with
the pinhole in :mod:`coperceive.project`. Neither figure imports a web
framework. Image bytes stay in the scene directory.

The bird's-eye figure can also draw the prediction rows of one evaluated run
(``docs/spec/predictions.md`` §Colours and styles) on top of the ground-truth
boxes: ``tp`` solid teal, ``fp`` dashed amber, ``miss`` dotted violet and
thicker, ``ignored`` and ``below_threshold`` thin grey at half opacity. A
ground-truth box that was matched (a ``gt`` row with status ``tp``) is not drawn
again; its ground-truth wire is dimmed to 40 % so the ``tp`` wire reads on top.

:func:`render_bev_pair` sets two evaluated runs side by side at one sample, from the box
comparison document that :mod:`coperceive.comparison_figure` reads.

Agents are coloured by type unless a caller asks for ``agent_colors="agent"``. Then
each agent takes its colour from :mod:`coperceive.agent_palette`, the table the viewer
reads, and the bird's-eye legend names the shown agents instead of listing raw ids.
With ``agent_colors="type"`` (the default) a figure is the same bytes as before that
option existed; ``tests/test_plot_agent_colours.py`` holds it to a frozen copy.
"""

from __future__ import annotations

import array
import math
import sys
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, cast

import numpy as np

if TYPE_CHECKING:
    from matplotlib.artist import Artist
    from matplotlib.axes import Axes
    from matplotlib.figure import Figure
    from matplotlib.legend import Legend
    from matplotlib.typing import LineStyleType

from coperceive import agent_palette
from coperceive.comparison_figure import (
    RUN_LETTERS,
    STATUS_LETTERS,
    RunBars,
    RunPair,
    check_radius,
    draw_bars,
    metres,
    outside_text,
    plain,
    run_handles,
)
from coperceive.errors import CoperceiveError
from coperceive.evaluation.geometry import WorldBox, footprint
from coperceive.hdmap.opendrive import LAYER_LANE_CENTRE, LAYER_ROAD_EDGE, MapPolyline
from coperceive.hdmap.store import HdMap
from coperceive.images import open_image
from coperceive.model import Agent, Annotation, Modality, Scene, Sensor
from coperceive.pair_layout import (
    BESIDE_IN,
    LEFT_IN,
    PAGE_HEIGHT_IN,
    PAGE_WIDTH_IN,
    SECOND_LEFT_IN,
    Label,
    Panels,
    arrange_panels,
    place_labels,
    rect_of,
)
from coperceive.project import (
    ProjectionStatus,
    box_world_points,
    project_box,
    project_camera_point,
)
from coperceive.se3 import SE3
from coperceive.transform import lookup_pose, sensor_frame, transform, world_frame
from coperceive.viewdata import image_path, pose_times, world_points

_FORMATS = frozenset({"png", "svg", "pdf"})
_THEMES = frozenset({"dark", "light"})
_COLOR_BY = frozenset({"agent", "class"})
_BOX_STYLES = frozenset({"wire", "solid"})
_NEAR_M = 120.0
_AGENT_COLORS = {
    "vehicle": "#e67828",
    "uav": "#2878dc",
    "infrastructure": "#3d9a86",
    "other": "#b06a9a",
}
_CLASS_COLORS = {
    "car": "#e67828",
    "truck": "#c45c26",
    "bus": "#d4a017",
    "pedestrian": "#3d9a86",
    "cyclist": "#2878dc",
    "bicycle": "#2878dc",
    "motorcycle": "#6a5acd",
    "barrier": "#9aa7b2",
    "traffic_cone": "#e07a72",
}
_FALLBACK = ("#b06a9a", "#5aa0c4", "#c4a15a", "#7dcea0")
_MATCHED_GT_ALPHA = 0.4
# Extra width, in points, of the dark edge under an agent-coloured line on the light theme.
_CASING_PT = 1.2
# Width, in points, of the dark edge around an agent-coloured lidar point on the light theme.
_POINT_EDGE_PT = 0.3
_SAME_BOX_M = 0.01
# The two-run figure. The widest text it draws, in inches: over the whole page, over a panel
# (what it may take beyond the panel's own width) and beside an agent's marker.
_PAIR_PAGE_TEXT_IN = 9.6
_PAIR_PANEL_MORE_IN = 0.35
_PAIR_NAME_IN = 2.0
_PAIR_TITLE_PT = 11
_PAIR_TITLE_NAME = 60  # characters of an agent's name in the title; a longer one is cut there
_PAIR_DPI = 200  # its lines and letters are finer than those of the one-run figure
# Its boxes stand out from the lidar and the trails: a least width of the outlines, a wider
# line in the panel's colour under them, and a rim in that colour around letters and names.
_PAIR_BOX_PT = 1.5
_PAIR_GROUND_PT = 4.5
_PAIR_RIM_PT = 2.0
_PAIR_LETTER_PT = 7.5
_PAIR_NAME_PT = 6.5
# Statuses the evaluation leaves out of its scores.
_UNJUDGED = frozenset({"ignored", "below_threshold"})
# Its legend: the font size in points, the most entries in a row, and what an entry takes
# beside its text, in inches (matplotlib's default line, gap and column spacing, 4.8 em).
_PAIR_LEGEND_PT = 8.0
_PAIR_COLUMNS = 5
_PAIR_ENTRY_IN = 4.8 * _PAIR_LEGEND_PT / 72.0
# Bottom face, wound so the polygon does not cross. Indices into the eight
# corners that follow the centre in box_world_points.
_FOOTPRINT = (0, 4, 6, 2)
_BOX_EDGES = (
    (0, 4),
    (1, 5),
    (2, 6),
    (3, 7),
    (0, 2),
    (1, 3),
    (4, 6),
    (5, 7),
    (0, 1),
    (2, 3),
    (4, 5),
    (6, 7),
)


class PlotError(Exception):
    """The figure cannot be written. The message is safe to show."""


class PlotNotFound(PlotError):
    """A sample, camera, or image file is missing."""


@dataclass(frozen=True)
class _BoxDraw:
    center: tuple[float, float, float]
    ring: tuple[tuple[float, float], ...]
    annotation: Annotation
    agent: Agent


@dataclass(frozen=True)
class PredictionDraw:
    """One ``matches.parquet`` row to draw: a world-frame box with its status.

    ``kind`` is ``prediction`` or ``gt``; ``status`` is one of the §Matching
    words. A ``gt`` row with status ``tp`` dims the matching ground-truth box
    and draws nothing itself.
    """

    center: tuple[float, float, float]
    size_lwh: tuple[float, float, float]
    rotation: SE3
    status: str
    kind: str


@dataclass(frozen=True)
class _StatusStyle:
    color: str
    linestyle: LineStyleType
    linewidth: float
    alpha: float


# §Colours and styles. Dash lengths are in points; the page uses metres.
_STATUS_STYLES: dict[str, _StatusStyle] = {
    "tp": _StatusStyle("#1FA3A3", "-", 1.0, 1.0),
    "fp": _StatusStyle("#E0A431", (0, (4, 2)), 1.0, 1.0),
    "miss": _StatusStyle("#8E6CEF", (0, (1, 2)), 1.5, 1.0),
    "ignored": _StatusStyle("#6B6B6B", "-", 0.8, 0.5),
    "below_threshold": _StatusStyle("#6B6B6B", "-", 0.8, 0.5),
}


@dataclass(frozen=True)
class PlotResult:
    dest: Path
    format: str
    time_us: int
    width: int
    height: int
    map_drawn: bool
    points: int
    boxes: int
    predictions: int = 0


@dataclass(frozen=True)
class PairResult:
    """What :func:`render_bev_pair` drew. ``boxes`` is the count in panel A and in panel B,
    ``outside`` the boxes of each run per status that are not drawn because they lie outside;
    ``points`` counts the lidar points in view, and ``extent_m`` is the (west, east, south,
    north) both panels share."""

    dest: Path
    format: str
    time_us: int
    width: int
    height: int
    map_drawn: bool
    points: int
    boxes: tuple[int, int]
    outside: tuple[Mapping[str, int], Mapping[str, int]]
    extent_m: tuple[float, float, float, float]


@dataclass(frozen=True)
class _Theme:
    bg: str
    axes: str
    text: str
    muted: str
    spine: str
    lane: str
    edge: str
    grid: str


_mpl_cache: tuple[type, type, type, type, type] | None = None


def _get_mpl() -> tuple[type, type, type, type, type]:
    global _mpl_cache
    if _mpl_cache is not None:
        return _mpl_cache
    try:
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        from matplotlib.backends.backend_svg import FigureCanvasSVG
        from matplotlib.figure import Figure
        from matplotlib.lines import Line2D
        from matplotlib.patches import Polygon

        _mpl_cache = (Figure, FigureCanvasAgg, FigureCanvasSVG, Line2D, Polygon)
        return _mpl_cache
    except ImportError as exc:
        raise PlotError("matplotlib is required for plotting and figure export.") from exc


def _figure_cls() -> type:
    return _get_mpl()[0]


def _canvas_agg_cls() -> type:
    return _get_mpl()[1]


def _canvas_svg_cls() -> type:
    return _get_mpl()[2]


def _line2d_cls() -> type:
    return _get_mpl()[3]


def _polygon_cls() -> type:
    return _get_mpl()[4]


def render_bev(
    scene: Scene,
    dest: Path,
    *,
    time_us: int | None = None,
    hdmap: HdMap | None = None,
    format: str | None = None,
    theme: str = "dark",
    color_by: str = "agent",
    points: bool = True,
    boxes: bool = True,
    draw_map: bool = True,
    box_style: str = "wire",
    hidden_classes: tuple[str, ...] = (),
    agents: tuple[str, ...] | None = None,
    predictions: Sequence[PredictionDraw] = (),
    agent_colors: str = "type",
) -> PlotResult:
    """Write a bird's-eye PNG or SVG for one recorded sample.

    ``predictions`` are the match rows of one run at that sample; they are drawn
    after the ground-truth boxes in the status styles and counted in
    ``PlotResult.predictions`` (matched ``gt`` rows only dim and are not counted).

    ``agent_colors`` is ``type`` (each agent in the colour of its type) or ``agent``
    (one colour per agent, as in the viewer). In ``agent`` mode the legend names the
    shown agents in palette-slot order, agents after the eighth share one grey entry,
    and on the light theme agent-coloured lines, filled boxes and lidar points get a
    dark edge, because several palette colours are too light to read on a near-white
    background.
    """
    fmt = _file_format(dest, format)
    colors = _theme(theme)
    style = _box_style(box_style)
    mode = _color_mode(color_by)
    inks = _agent_inks(scene, agent_colors)
    casing = colors.text if inks is not None and theme == "light" else None
    box_casing = casing if mode == "agent" else None
    hidden = _class_filter(hidden_classes)
    chosen = _chosen_agents(scene, agents)
    when = _sample_time(scene, time_us)
    wires, matched = _prediction_wires(predictions)
    anchors = _anchors(chosen, when)
    trails = _trails(chosen)
    window_points: list[tuple[float, float]] = [point for point in anchors if point is not None]
    window_points.extend(point for trail in trails.values() for point in trail)
    drawn_boxes = _boxes(scene, when, chosen, hidden) if boxes else ()
    window_points.extend((item.center[0], item.center[1]) for item in drawn_boxes)
    window_points.extend((item.center[0], item.center[1]) for item, _ring in wires)
    sweeps = _lidar(scene, when, chosen, anchors) if points else ()
    window_points.extend((point[0], point[1]) for _agent, cloud in sweeps for point in cloud)
    if not window_points:
        raise PlotError("nothing to plot at this sample")
    bounds = _square(window_points)

    figure = _figure_cls()(figsize=(8.0, 8.0), dpi=120, facecolor=colors.bg)
    axes = _axes(figure)
    _style_axes(axes, colors)
    map_drawn = False
    if draw_map and hdmap is not None:
        map_drawn = _draw_map(axes, hdmap, bounds, colors)
    point_count = _draw_sweeps(axes, sweeps, inks, casing)
    _draw_trails(axes, trails, inks, casing)
    for item in drawn_boxes:
        color = _box_color(item.agent, item.annotation, mode, inks)
        face = color if style == "solid" else "none"
        alpha = _MATCHED_GT_ALPHA if _is_matched(item.center, matched) else 0.95
        if box_casing is not None and style == "solid":
            # The edge of a filled box is its own outline, drawn first. A stroke effect on
            # the filled patch would paint the face a second time and undo the dimming.
            axes.add_patch(
                _polygon_cls()(
                    item.ring,
                    closed=True,
                    fill=False,
                    edgecolor=box_casing,
                    linewidth=1.1 + _CASING_PT,
                    alpha=alpha,
                    zorder=3.9,
                )
            )
        wire = axes.add_patch(
            _polygon_cls()(
                item.ring,
                closed=True,
                fill=style == "solid",
                facecolor=face,
                edgecolor=color,
                linewidth=1.1,
                alpha=alpha,
                zorder=4,
            )
        )
        front = (
            (item.ring[1][0] + item.ring[2][0]) / 2.0,
            (item.ring[1][1] + item.ring[2][1]) / 2.0,
        )
        heading = axes.plot(
            [item.center[0], front[0]],
            [item.center[1], front[1]],
            color=color,
            linewidth=1.1,
            alpha=alpha,
            solid_capstyle="butt",
            zorder=4,
        )
        _case(heading if style == "solid" else [wire, *heading], box_casing, 1.1)
    statuses_drawn = _draw_wires(axes, wires)
    _draw_markers(axes, chosen, anchors, inks, colors)
    axes.set_xlim(bounds[0], bounds[1])
    axes.set_ylim(bounds[2], bounds[3])
    axes.set_aspect("equal", adjustable="box")
    axes.set_xlabel("east (m)")
    axes.set_ylabel("north (m)")
    axes.set_title(f"{scene.scene_id} at {when} µs")
    handles, labels = axes.get_legend_handles_labels()
    if inks is not None:
        handles, labels = _agent_legend(chosen, inks, casing)
    for status in statuses_drawn:
        handles.append(_status_handle(status))
        labels.append(status)
    if handles:
        _style_legend(
            axes.legend(handles, labels, loc="lower left", frameon=True, fontsize=8), colors
        )
    width, height = _write(figure, dest, fmt)
    return PlotResult(
        dest, fmt, when, width, height, map_drawn, point_count, len(drawn_boxes), len(wires)
    )


def render_bev_pair(
    scene: Scene,
    dest: Path,
    pair: RunPair,
    *,
    bars: RunBars | None = None,
    hdmap: HdMap | None = None,
    format: str | None = None,
    theme: str = "dark",
    points: bool = True,
    draw_map: bool = True,
    agent_colors: str = "type",
    radius_m: float | None = None,
) -> PairResult:
    """Write two bird's-eye panels of one sample: run A left of run B, or above it.

    ``pair`` and ``bars`` come from one box comparison document
    (:mod:`coperceive.comparison_figure`); nothing is matched and no AP is computed here.
    Both panels have the same extent, map, lidar, trails and markers, so what differs is the
    runs. A box is drawn in its status style with its status letter, an agent's marker with
    the words of its legend entry, and one legend names the agents and the statuses drawn.
    ``bars`` adds each run's AP per distance and occlusion bin over the whole scene.

    The boxes come first: the lidar is one pale grey, the map and the trails are faint, and
    the arrangement of the panels is the one that draws the boxes largest
    (:func:`coperceive.pair_layout.arrange_panels`). The extent holds every box either
    evaluation judged and the agents' positions. An ignored box does not widen it, and the
    text over a panel counts those left out.

    With ``radius_m`` the panels show only what lies within that horizontal distance of the
    output's agent, the limit included: a box by its centre, as the evaluation measures its
    range, and an agent by its position. The text over a panel then counts the boxes left
    out per status, and the title names the agents left out: those farther away, and those
    without a position at the sample whose trail stays outside too. The bars stay those of
    the whole scene.

    ``agent_colors`` is as in :func:`render_bev`; with ``type`` the legend and the markers
    name the agent types.
    """
    fmt = _file_format(dest, format)
    colors = _theme(theme)
    inks = _agent_inks(scene, agent_colors)
    edge = colors.text if theme == "light" else None
    casing = edge if inks is not None else None
    when = _sample_time(scene, pair.time_us)
    every = [_prediction_wires(prediction_draws(panel.rows))[0] for panel in pair.panels]
    everyone = _anchors(scene.agents, when)
    trails = _trails(scene.agents)
    centre = _crop_centre(scene.agents, everyone, pair.agent_id, radius_m)

    def near(x: float, y: float) -> bool:
        return centre is None or math.dist((x, y), centre[:2]) <= centre[2]

    # An agent without a position at the sample has only its trail to show. When that does not
    # reach into the radius either, nothing is drawn of it, and the title says so.
    placed = tuple(zip(scene.agents, everyone, strict=True))
    kept = tuple(
        (agent, xy)
        for agent, xy in placed
        if centre is None or any(near(*at) for at in (trails[agent] if xy is None else (xy,)))
    )
    agents, anchors = tuple(agent for agent, _xy in kept), tuple(xy for _agent, xy in kept)
    far = [agent for agent, xy in placed if xy is not None and not near(*xy)]
    lost = [agent for agent, xy in placed if xy is None and agent not in agents]
    wires = [tuple((item, ring) for item, ring in side if near(*item.center[:2])) for side in every]
    rings = [ring for side in wires for _item, ring in side]
    if centre is None:
        judged = [ring for side in wires for item, ring in side if item.status not in _UNJUDGED]
        rings = judged or rings
    window = [point for point in anchors if point is not None]
    window.extend(corner for ring in rings for corner in ring)
    if not window:
        raise PlotError("nothing to plot at this sample")

    def legend_of(statuses: set[str]) -> tuple[list[Artist], list[str], int, float]:
        """The entries for these statuses, their columns, and the inches from the top of the
        legend to the end of the page."""
        handles, labels = _agent_handles(agents, inks, casing)
        for status, (letter, words) in STATUS_LETTERS.items():
            if status in statuses:
                handles.append(_status_handle(status, least=_PAIR_BOX_PT, casing=edge))
                labels.append(f"{letter}: {words}")
        if bars is not None:
            both = zip(RUN_LETTERS, run_handles(colors.text, colors.axes), strict=True)
            for letter, handle in both:
                handles.append(handle)
                labels.append(f"AP of run {letter}")
        labels = [plain(label) for label in labels]
        columns = _legend_columns(labels)
        rows = -(-len(handles) // columns)
        foot = 0.25 + 0.2 * rows + (0.0 if bars is None else 0.4 + 1.9 + 0.95)
        return handles, labels, columns, foot

    # From the top, in inches: title, panels with their titles and axes, legend, bars. A panel
    # title has the run's name, its counts, and a line for the boxes outside. Which ignored
    # boxes are outside is not known before the panels are, so there is room for that line
    # whenever a box could be outside, and for the legend with and without their entry. With a
    # radius every box within it is drawn, and there is room for a second line in the title
    # and for two over a panel.
    held = {item.status for side in wires for item, _ring in side}
    top = 0.42 if centre is None else 0.61
    lines = 1 + max(len(panel.summary.split("\n")) for panel in pair.panels)
    lines += bool(held & _UNJUDGED) if centre is None else 2
    block, axis_in = 0.08 + 0.15 * lines, 0.55
    foot = max(legend_of(held)[3], legend_of(held - _UNJUDGED)[3])
    room = PAGE_HEIGHT_IN - top - block - axis_in - foot
    panels = arrange_panels(window, room, block + axis_in)
    bounds = panels.bounds
    tops = [top + block] * 2
    if panels.stacked:
        tops[1] += panels.height_in + axis_in + block
    legend_top = tops[1] + panels.height_in + axis_in
    drawn = [tuple((item, ring) for item, ring in side if _within(ring, bounds)) for side in wires]
    outside = [
        Counter(item.status for item, _ring in all_of)
        - Counter(item.status for item, _ring in shown)
        for all_of, shown in zip(every, drawn, strict=True)
    ]
    handles, labels, columns, foot = legend_of({item.status for side in drawn for item, _ in side})
    height = legend_top + foot
    clouds = _lidar(scene, when, scene.agents, everyone) if points else ()
    seen = [
        point[:2]
        for _agent, cloud in clouds
        for point in cloud
        if _within((point[:2],), bounds) and near(*point[:2])
    ]
    trails = {agent: trails[agent] for agent in agents}

    figsize = (PAGE_WIDTH_IN, height)
    figure = _figure_cls()(figsize=figsize, dpi=_PAIR_DPI, facecolor=colors.bg)

    def place(left: float, top: float, wide: float, high: float) -> Axes:
        bottom = 1.0 - (top + high) / height
        box = (left / PAGE_WIDTH_IN, bottom, wide / PAGE_WIDTH_IN, high / height)
        axes = figure.add_axes(box)
        _style_axes(axes, colors)
        return axes

    title = plain(f"{scene.scene_id} at {when} µs, output {pair.agent_id}/{pair.source}")
    if centre is not None:
        title += "\n" + _crop_title(agents, far, lost, pair.agent_id, centre[2])
    size = _fit(title, _PAIR_TITLE_PT, _PAIR_PAGE_TEXT_IN)
    figure.suptitle(title, y=1.0 - 0.12 / height, va="top", fontsize=size, color=colors.text)
    titles: list[str] = []
    for letter, panel, left_out in zip(RUN_LETTERS, pair.panels, outside, strict=True):
        parts = (f"{letter}: {panel.run_id}", panel.summary, outside_text(left_out, radius_m))
        titles.append(plain("\n".join(part for part in parts if part)))
    # Both panels in one size, that of the longer line.
    size = min(_fit(text, 9, panels.width_in + _PAIR_PANEL_MORE_IN) for text in titles)
    map_drawn = False
    for left, start, text, side in zip(panels.left_in, tops, titles, drawn, strict=True):
        axes = place(left, start, panels.width_in, panels.height_in)
        if draw_map and hdmap is not None:
            map_drawn = _draw_map(axes, hdmap, bounds, colors, alpha=0.4)
        if seen:
            # One opaque tone for every agent: points on top of each other get no darker.
            xs, ys = zip(*seen, strict=True)
            axes.scatter(xs, ys, s=1.0, c=colors.grid, linewidths=0, rasterized=True, zorder=2)
        _draw_trails(axes, trails, inks, casing, width=1.0, alpha=0.5)
        # The circle is there where it crosses the panel; a wider one leaves nothing to cut.
        if centre is not None and not all(near(x, y) for x in bounds[:2] for y in bounds[2:]):
            _draw_crop(axes, centre, colors)
        _draw_ground(axes, [ring for _item, ring in side], colors)
        _draw_wires(axes, side, least=_PAIR_BOX_PT, casing=edge)
        _draw_markers(axes, agents, anchors, inks, colors, size=16)
        _draw_texts(axes, side, agents, anchors, inks, panels, colors)
        axes.set_xlim(bounds[0], bounds[1])
        axes.set_ylim(bounds[2], bounds[3])
        axes.set_aspect("equal", adjustable="box")
        # The default ticks also depend on rounding in the size, so two panels could differ.
        axes.locator_params(axis="x", nbins=round(1.2 * panels.width_in))
        axes.locator_params(axis="y", nbins=max(5, round(1.8 * panels.height_in)))
        axes.set_xlabel("east (m)")
        axes.set_ylabel("north (m)")
        axes.set_title(text, fontsize=size, color=colors.text)
    if handles:
        legend = figure.legend(
            handles,
            labels,
            loc="upper center",
            bbox_to_anchor=(0.5, 1.0 - legend_top / height),
            ncols=columns,
            frameon=True,
            fontsize=_PAIR_LEGEND_PT,
        )
        _style_legend(legend, colors)
    if bars is not None:
        bars_top = height - 0.95 - 1.9
        for left, chart in zip((LEFT_IN, SECOND_LEFT_IN), bars.charts, strict=True):
            axes = place(left, bars_top, BESIDE_IN, 1.9)
            draw_bars(axes, chart, bars.ap_label, ink=colors.text, paper=colors.axes)
            axes.title.set_color(colors.text)
    width, tall = _write(figure, dest, fmt)
    return PairResult(
        dest,
        fmt,
        when,
        width,
        tall,
        map_drawn,
        len(seen),
        (len(drawn[0]), len(drawn[1])),
        (outside[0], outside[1]),
        bounds,
    )


def _crop_centre(
    agents: tuple[Agent, ...],
    anchors: tuple[tuple[float, float] | None, ...],
    agent_id: str,
    radius_m: float | None,
) -> tuple[float, float, float] | None:
    """East, north and radius of the crop around ``agent_id``; ``None`` without a radius."""
    if radius_m is None:
        return None
    check_radius(radius_m)
    for agent, xy in zip(agents, anchors, strict=True):
        if agent.agent_id == agent_id and xy is not None:
            return (*xy, float(radius_m))
    raise PlotError(
        f"agent {agent_id!r} has no position at this sample, so nothing can be measured from "
        "it; leave the radius out or choose another sample"
    )


def _crop_title(
    agents: tuple[Agent, ...],
    far: Sequence[Agent],
    lost: Sequence[Agent],
    agent_id: str,
    radius_m: float,
) -> str:
    """The title's line on a crop: its radius, the agent in the middle, by its shown name and
    its id, the agents farther away, and those without a position (``lost``). It names as
    many of each as fit and counts the rest.
    """
    shown = next(_title_name(agent) for agent in agents if agent.agent_id == agent_id)
    middle = _one_line(agent_id) or shown
    if shown != middle:
        middle = f"{shown} ({middle})"
    start = f"within {metres(radius_m)} of {middle}"
    groups = [
        (words, [_title_name(agent) for agent in group])
        for words, group in (("farther away", far), ("no position", lost))
        if group
    ]

    def line(count: int) -> str:
        said = "".join(f"; {words}: {_first_of(names, count)}" for words, names in groups)
        return plain(start + said)

    most = max((len(names) for _words, names in groups), default=0)
    title = line(most)
    if _text_width(title, _PAIR_TITLE_PT) <= _PAIR_PAGE_TEXT_IN:
        return title
    title = line(0)
    for count in range(1, most):
        longer = line(count)
        if _text_width(longer, _PAIR_TITLE_PT) > _PAIR_PAGE_TEXT_IN:
            break
        title = longer
    return title


def _first_of(names: Sequence[str], count: int) -> str:
    """The first ``count`` names and the number of the others; without a name, how many agents
    there are."""
    rest = len(names) - count
    if count == 0:
        return f"{rest} {'agent' if rest == 1 else 'agents'}"
    return ", ".join(names[:count]) + (f" and {rest} more" if rest > 0 else "")


def _title_name(agent: Agent) -> str:
    """The agent's shown name, else its id; ``?`` when neither has a printable letter."""
    return _one_line(agent.display_name or "") or _one_line(agent.agent_id) or "?"


def _one_line(name: str) -> str:
    """``name`` on one line and not longer than the title can hold; a cut one ends in dots."""
    line = " ".join("".join(sign if sign.isprintable() else " " for sign in name).split())
    return line if len(line) <= _PAIR_TITLE_NAME else line[: _PAIR_TITLE_NAME - 1] + "…"


def _within(
    places: Iterable[tuple[float, float]], bounds: tuple[float, float, float, float]
) -> bool:
    west, east, south, north = bounds
    return all(west <= x <= east and south <= y <= north for x, y in places)


def render_overlay(
    scene: Scene,
    scene_dir: Path,
    dest: Path,
    *,
    agent_id: str,
    sensor_id: str,
    time_us: int | None = None,
    format: str | None = None,
    theme: str = "dark",
    color_by: str = "agent",
    points: bool = True,
    boxes: bool = True,
    box_style: str = "wire",
    hidden_classes: tuple[str, ...] = (),
    agents: tuple[str, ...] | None = None,
    agent_colors: str = "type",
) -> PlotResult:
    """Write the camera image with projected boxes and lidar.

    ``agent_colors`` is ``type`` or ``agent``, as in :func:`render_bev`. The camera
    figure has no legend in either mode.
    """
    fmt = _file_format(dest, format)
    colors = _theme(theme)
    style = _box_style(box_style)
    mode = _color_mode(color_by)
    inks = _agent_inks(scene, agent_colors)
    hidden = _class_filter(hidden_classes)
    chosen = _chosen_agents(scene, agents)
    when = _sample_time(scene, time_us)
    sensor = _camera(scene, agent_id, sensor_id)
    relative = image_path(scene, when, agent_id, sensor_id)
    if relative is None:
        raise PlotNotFound("image not found")
    image_file = _confine_file(scene_dir, relative)
    opened = open_image(image_file)
    try:
        rgb = opened.convert("RGB")
        # Copy before the file closes. asarray can be a view of the Pillow buffer.
        pixels = cast(np.ndarray[tuple[int, int, int], np.dtype[np.uint8]], np.array(rgb))
        image_size = rgb.size
    finally:
        opened.close()
    figure = _figure_cls()(
        figsize=(image_size[0] / 100.0, image_size[1] / 100.0),
        dpi=100,
        facecolor=colors.bg,
    )
    axes = _axes(figure)
    axes.set_position((0.0, 0.0, 1.0, 1.0))
    axes.imshow(pixels, origin="upper", interpolation="nearest", aspect="auto")
    axes.set_axis_off()
    scale_u = image_size[0] / sensor.image_width_px if sensor.image_width_px else 1.0
    scale_v = image_size[1] / sensor.image_height_px if sensor.image_height_px else 1.0
    box_count = 0
    if boxes:
        box_count = _draw_overlay_boxes(
            axes, scene, when, chosen, hidden, sensor, mode, style, scale_u, scale_v, inks
        )
    point_count = 0
    if points:
        point_count = _draw_overlay_points(
            axes, scene, when, chosen, sensor, scale_u, scale_v, inks
        )
    # imshow places each pixel centre on an integer. Limits of (0, width)
    # leave half a pixel of the figure colour on the far edge, and
    # matplotlib 3.10 rounds that into a full empty row.
    axes.set_xlim(-0.5, image_size[0] - 0.5)
    axes.set_ylim(image_size[1] - 0.5, -0.5)
    axes.set_aspect("auto")
    axes.set_position((0.0, 0.0, 1.0, 1.0))
    axes.text(
        0.01,
        0.98,
        f"{scene.scene_id} {agent_id}/{sensor_id} at {when} µs",
        transform=axes.transAxes,
        color="#f4f1ea",
        fontsize=11,
        verticalalignment="top",
    )
    width, height = _write(figure, dest, fmt)
    return PlotResult(dest, fmt, when, width, height, False, point_count, box_count)


def prediction_draws(rows: Iterable[Mapping[str, object]]) -> tuple[PredictionDraw, ...]:
    """The ``PredictionDraw`` items of the ``/frame`` rows (``coperceive.evalview``)."""
    items: list[PredictionDraw] = []
    for row in rows:
        center = _triple(row.get("center"))
        size = _triple(row.get("size_lwh"))
        pose = row.get("pose")
        if not isinstance(pose, Mapping):
            raise PlotError("a prediction row has no pose")
        quaternion = cast(Mapping[str, object], pose)
        rotation = SE3(
            _number(quaternion.get("qw")),
            _number(quaternion.get("qx")),
            _number(quaternion.get("qy")),
            _number(quaternion.get("qz")),
            0.0,
            0.0,
            0.0,
        )
        status = row.get("status")
        kind = row.get("kind")
        if not isinstance(status, str) or not isinstance(kind, str):
            raise PlotError("a prediction row has no status")
        items.append(PredictionDraw(center, size, rotation, status, kind))
    return tuple(items)


def _triple(value: object) -> tuple[float, float, float]:
    if not isinstance(value, (list, tuple)) or len(cast(Sequence[object], value)) != 3:
        raise PlotError("a prediction row has a bad box")
    x, y, z = cast(Sequence[object], value)
    return (_number(x), _number(y), _number(z))


def _number(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PlotError("a prediction row has a bad number")
    return float(value)


def _prediction_wires(
    predictions: Sequence[PredictionDraw],
) -> tuple[
    tuple[tuple[PredictionDraw, tuple[tuple[float, float], ...]], ...], list[tuple[float, float]]
]:
    """The rows to draw with their footprints, and the centres of matched GT boxes."""
    if len(predictions) > 20000:
        raise PlotError("at most 20000 prediction rows")
    wires: list[tuple[PredictionDraw, tuple[tuple[float, float], ...]]] = []
    matched: list[tuple[float, float]] = []
    for item in predictions:
        if item.status not in _STATUS_STYLES:
            raise PlotError(f"unknown prediction status {item.status!r}")
        if item.kind == "gt" and item.status == "tp":
            matched.append((item.center[0], item.center[1]))
            continue
        ring = footprint(WorldBox(item.center, item.size_lwh, item.rotation))
        wires.append((item, ring))
    return tuple(wires), matched


def _is_matched(center: tuple[float, float, float], matched: list[tuple[float, float]]) -> bool:
    limit = _SAME_BOX_M * _SAME_BOX_M
    return any((center[0] - x) ** 2 + (center[1] - y) ** 2 <= limit for x, y in matched)


def _file_format(dest: Path, fmt: str | None) -> str:
    chosen = fmt
    if chosen is None:
        suffix = dest.suffix.lower().lstrip(".")
        chosen = suffix if suffix in _FORMATS else ""
    if chosen not in _FORMATS:
        raise PlotError("format must be png, svg, or pdf")
    if dest.suffix.lower() != f".{chosen}":
        raise PlotError("the output path must end in .png, .svg, or .pdf and match the format")
    return chosen


def _theme(name: str) -> _Theme:
    if name not in _THEMES:
        raise PlotError("theme must be dark or light")
    if name == "light":
        return _Theme(
            "#f4f1ea", "#fffcf7", "#1c1f1a", "#5c584e", "#d3cec2", "#1d6b52", "#5c584e", "#d3cec2"
        )
    return _Theme(
        "#121410", "#0e100d", "#e7e4da", "#9a9588", "#2e332c", "#7dcea0", "#9aa7b2", "#2e332c"
    )


def _box_style(name: str) -> str:
    if name not in _BOX_STYLES:
        raise PlotError("box style must be wire or solid")
    return name


def _color_mode(name: str) -> str:
    if name not in _COLOR_BY:
        raise PlotError("color must be agent or class")
    return name


def _agent_inks(scene: Scene, name: str) -> dict[str, str] | None:
    """The scene's ``agent_id -> colour`` table, or ``None`` when agents take their type colour.

    The table covers the scene's whole agent set, so hiding an agent never moves another
    agent to a different colour.
    """
    if name not in agent_palette.AGENT_COLOR_MODES:
        raise PlotError(agent_palette.UNKNOWN_AGENT_COLOR_MODE)
    if name == "type":
        return None
    return agent_palette.agent_colors(
        (agent.agent_id, agent.agent_type.value) for agent in scene.agents
    )


def _class_filter(names: tuple[str, ...]) -> frozenset[str]:
    if len(names) > 40:
        raise PlotError("at most 40 hidden classes")
    for name in names:
        if name == "" or len(name) > 64:
            raise PlotError("bad class name")
    return frozenset(names)


def _chosen_agents(scene: Scene, agents: tuple[str, ...] | None) -> tuple[Agent, ...]:
    if agents is None:
        return scene.agents
    if len(agents) > 32:
        raise PlotError("at most 32 agents")
    known = {agent.agent_id: agent for agent in scene.agents}
    chosen: list[Agent] = []
    for agent_id in agents:
        if agent_id == "" or len(agent_id) > 64:
            raise PlotError("bad agent id")
        agent = known.get(agent_id)
        if agent is None:
            raise PlotError(f"unknown agent {agent_id}")
        chosen.append(agent)
    if not chosen:
        raise PlotError("no agents selected")
    return tuple(chosen)


def _sample_time(scene: Scene, time_us: int | None) -> int:
    times = pose_times(scene)
    if not times:
        raise PlotError("scene has no pose times")
    if time_us is None:
        return times[0]
    if time_us not in times:
        raise PlotNotFound(f"{time_us} is not a recorded sample")
    return time_us


def _camera(scene: Scene, agent_id: str, sensor_id: str) -> Sensor:
    try:
        sensor = scene.sensor(agent_id, sensor_id)
    except KeyError as exc:
        raise PlotNotFound("camera not found") from exc
    if sensor.modality is not Modality.CAMERA:
        raise PlotError("that sensor is not a camera")
    if None in (sensor.fx, sensor.fy, sensor.cx, sensor.cy):
        raise PlotError("that camera has no pinhole")
    return sensor


def _confine_file(scene_dir: Path, relative: str) -> Path:
    root = scene_dir.resolve()
    target = (root / relative).resolve()
    if not target.is_relative_to(root):
        raise PlotError("image path leaves the scene")
    if not target.is_file():
        raise PlotNotFound("image not found")
    return target


def _anchors(agents: tuple[Agent, ...], time_us: int) -> tuple[tuple[float, float] | None, ...]:
    found: list[tuple[float, float] | None] = []
    for agent in agents:
        try:
            pose = lookup_pose(agent, time_us, max_gap_us=0)
        except CoperceiveError:
            found.append(None)
            continue
        found.append((pose.tx, pose.ty))
    return tuple(found)


def _trails(agents: tuple[Agent, ...]) -> dict[Agent, tuple[tuple[float, float], ...]]:
    return {
        agent: tuple((pose.world_from_body.tx, pose.world_from_body.ty) for pose in agent.poses)
        for agent in agents
    }


def _boxes(
    scene: Scene,
    time_us: int,
    agents: tuple[Agent, ...],
    hidden: frozenset[str],
) -> tuple[_BoxDraw, ...]:
    shown = {agent.agent_id: agent for agent in agents}
    rows: list[_BoxDraw] = []
    for annotation in scene.annotations:
        agent = shown.get(annotation.agent_id)
        if annotation.time_us != time_us or agent is None or annotation.category in hidden:
            continue
        try:
            world = box_world_points(scene, annotation, max_gap_us=0)
        except CoperceiveError:
            continue
        ring = tuple((world[index + 1][0], world[index + 1][1]) for index in _FOOTPRINT)
        rows.append(_BoxDraw(world[0], ring, annotation, agent))
    return tuple(rows)


def _lidar(
    scene: Scene,
    time_us: int,
    agents: tuple[Agent, ...],
    anchors: tuple[tuple[float, float] | None, ...],
) -> tuple[tuple[Agent, tuple[tuple[float, float, float], ...]], ...]:
    shown = {agent.agent_id: agent for agent in agents}
    centres = [point for point in anchors if point is not None]
    rows: list[tuple[Agent, tuple[tuple[float, float, float], ...]]] = []
    for cloud in scene.point_clouds:
        if cloud.time_us != time_us:
            continue
        agent = shown.get(cloud.agent_id)
        if agent is None:
            continue
        try:
            sensor = scene.sensor(cloud.agent_id, cloud.sensor_id)
        except KeyError:
            continue
        if sensor.modality is not Modality.LIDAR:
            continue
        try:
            decoded = _xyz(world_points(scene, cloud))
        except CoperceiveError:
            continue
        kept = tuple(point for point in decoded if _near(point, centres))
        rows.append((agent, kept))
    return tuple(rows)


def _xyz(blob: bytes) -> tuple[tuple[float, float, float], ...]:
    values = array.array("f")
    values.frombytes(blob)
    if sys.byteorder != "little":
        values.byteswap()
    points: list[tuple[float, float, float]] = []
    for index in range(0, len(values), 3):
        points.append((float(values[index]), float(values[index + 1]), float(values[index + 2])))
    return tuple(points)


def _near(point: tuple[float, float, float], anchors: list[tuple[float, float]]) -> bool:
    if not anchors:
        return True
    limit = _NEAR_M * _NEAR_M
    return any((point[0] - x) ** 2 + (point[1] - y) ** 2 <= limit for x, y in anchors)


def _square(points: list[tuple[float, float]]) -> tuple[float, float, float, float]:
    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    span = max(max_x - min_x, max_y - min_y, 8.0)
    pad = max(12.0, span * 0.12)
    half = span / 2.0 + pad
    cx = (min_x + max_x) / 2.0
    cy = (min_y + max_y) / 2.0
    return (cx - half, cx + half, cy - half, cy + half)


def _overlaps(polyline: MapPolyline, bounds: tuple[float, float, float, float]) -> bool:
    if len(polyline.xyz) < 2:
        return False
    xs = [point[0] for point in polyline.xyz]
    ys = [point[1] for point in polyline.xyz]
    min_x, max_x, min_y, max_y = bounds
    return not (max(xs) < min_x or min(xs) > max_x or max(ys) < min_y or min(ys) > max_y)


def _draw_sweeps(
    axes: Axes,
    sweeps: tuple[tuple[Agent, tuple[tuple[float, float, float], ...]], ...],
    inks: Mapping[str, str] | None,
    casing: str | None,
) -> int:
    count = 0
    for agent, cloud in sweeps:
        if not cloud:
            continue
        xs = [point[0] for point in cloud]
        ys = [point[1] for point in cloud]
        axes.scatter(
            xs,
            ys,
            s=6,
            c=_agent_color(agent, inks),
            # No edge without a casing: ``None`` is the value matplotlib assumes anyway.
            edgecolors=casing,
            linewidths=0 if casing is None else _POINT_EDGE_PT,
            alpha=0.9,
            rasterized=True,
            zorder=2,
        )
        count += len(cloud)
    return count


def _draw_trails(
    axes: Axes,
    trails: Mapping[Agent, tuple[tuple[float, float], ...]],
    inks: Mapping[str, str] | None,
    casing: str | None,
    *,
    width: float = 1.4,
    alpha: float | None = None,
) -> None:
    for agent, trail in trails.items():
        if len(trail) < 1:
            continue
        drawn_trail = axes.plot(
            [point[0] for point in trail],
            [point[1] for point in trail],
            color=_agent_color(agent, inks),
            linewidth=width,
            alpha=alpha,
            solid_capstyle="round",
            label=agent.agent_id,
            zorder=3,
        )
        _case(drawn_trail, casing, width)


def _draw_wires(
    axes: Axes,
    wires: Iterable[tuple[PredictionDraw, tuple[tuple[float, float], ...]]],
    *,
    least: float = 0.0,
    casing: str | None = None,
) -> list[str]:
    """Draw each row in its status style; the statuses drawn, in the order they came.

    ``least`` is a least line width for the boxes the evaluation judged, and ``casing`` puts an
    edge under them: on a light ground the status colours alone are weak, amber most of all.
    """
    statuses: list[str] = []
    for item, ring in wires:
        status_style = _STATUS_STYLES[item.status]
        judged = item.status not in _UNJUDGED
        wide = max(status_style.linewidth, least if judged else 0.0)
        wire = axes.add_patch(
            _polygon_cls()(
                ring,
                closed=True,
                fill=False,
                edgecolor=status_style.color,
                linestyle=status_style.linestyle,
                linewidth=wide,
                alpha=status_style.alpha,
                zorder=4.5,
            )
        )
        _case([wire], casing if judged else None, wide)
        if item.status not in statuses:
            statuses.append(item.status)
    return statuses


def _draw_markers(
    axes: Axes,
    agents: tuple[Agent, ...],
    anchors: tuple[tuple[float, float] | None, ...],
    inks: Mapping[str, str] | None,
    colors: _Theme,
    *,
    size: float = 28,
) -> None:
    for agent, xy in zip(agents, anchors, strict=True):
        if xy is None:
            continue
        axes.scatter(
            [xy[0]],
            [xy[1]],
            s=size,
            c=_agent_color(agent, inks),
            edgecolors=colors.text,
            linewidths=0.6,
            zorder=5,
        )


def _draw_ground(
    axes: Axes, rings: Sequence[tuple[tuple[float, float], ...]], colors: _Theme
) -> None:
    """A solid line in the panel's colour under every box outline, so that points and trails
    keep off the outline and the gaps of a dashed one stay empty."""
    from matplotlib.collections import LineCollection

    closed = [(*ring, ring[0], ring[1]) for ring in rings]
    ground = LineCollection(closed, colors=colors.axes, linewidths=_PAIR_GROUND_PT, zorder=4.4)
    axes.add_collection(ground, autolim=False)


def _draw_crop(axes: Axes, centre: tuple[float, float, float], colors: _Theme) -> None:
    """The circle of a radius, and nothing of the map and the trails beyond it."""
    from matplotlib.patches import Circle

    circle = Circle(centre[:2], centre[2], fill=False, edgecolor=colors.muted, linewidth=0.6)
    circle.set_zorder(2.5)
    axes.add_patch(circle)
    for line in axes.lines:
        line.set_clip_path(circle)


def _draw_texts(
    axes: Axes,
    wires: Sequence[tuple[PredictionDraw, tuple[tuple[float, float], ...]]],
    agents: tuple[Agent, ...],
    anchors: tuple[tuple[float, float] | None, ...],
    inks: Mapping[str, str] | None,
    panels: Panels,
    colors: _Theme,
) -> None:
    """Write the status letter of each box, and at each marker what the legend calls its
    colour: the agent, or its type, in italics, which no letter has.

    The places keep the texts off each other, the markers and the boxes where there is room
    (:func:`coperceive.pair_layout.place_labels`); a text moved away gets a thin line to
    what it belongs to.
    """
    from matplotlib import patheffects

    rim = [patheffects.withStroke(linewidth=_PAIR_RIM_PT, foreground=colors.axes)]
    panel = (1.0, 72.0 * panels.width_in - 1.0, 1.0, 72.0 * panels.height_in - 1.0)
    boxes = [tuple(panels.points(corner) for corner in ring) for _item, ring in wires]
    names: list[tuple[str, tuple[float, float]]] = []
    marks: list[tuple[tuple[float, float], ...]] = []
    for agent, xy in zip(agents, anchors, strict=True):
        if xy is None:
            continue
        name = agent.agent_type.value if inks is None else agent.display_name or agent.agent_id
        names.append((plain(name), xy))
        x, y = panels.points(xy)
        west, east, south, north = x - 2.6, x + 2.6, y - 2.6, y + 2.6
        marks.append(((west, south), (east, south), (east, north), (west, north)))
    markers = [rect_of(mark) for mark in marks]
    shapes = [rect_of(ring) for ring in boxes]
    sizes = [_fit(name, _PAIR_NAME_PT, _PAIR_NAME_IN) for name, _xy in names]
    named = [
        _label(name, size, "normal", mark)
        for (name, _xy), size, mark in zip(names, sizes, marks, strict=True)
    ]
    at_markers = place_labels(named, markers, shapes, panel)
    letters = [
        _label(STATUS_LETTERS[item.status][0], _PAIR_LETTER_PT, "bold", ring)
        for (item, _ring), ring in zip(wires, boxes, strict=True)
    ]
    at_boxes = place_labels(letters, [*markers, *(at.rect for at in at_markers)], shapes, panel)
    texts = [
        (name, xy, size, "normal", "italic", at)
        for (name, xy), size, at in zip(names, sizes, at_markers, strict=True)
    ]
    texts += [
        (STATUS_LETTERS[item.status][0], item.center[:2], _PAIR_LETTER_PT, "bold", "normal", at)
        for (item, _ring), at in zip(wires, at_boxes, strict=True)
    ]
    for text, xy, size, weight, slant, at in texts:
        x, y = panels.points(xy)
        line = {"arrowstyle": "-", "linewidth": 0.5, "color": colors.text, "shrinkA": 0.0}
        axes.annotate(
            text,
            xy,
            xytext=(at.at[0] - x, at.at[1] - y),
            textcoords="offset points",
            ha="center",
            va="center_baseline",
            fontsize=size,
            fontweight=weight,
            fontstyle=slant,
            color=colors.text,
            path_effects=rim,
            arrowprops={**line, "shrinkB": 0.0} if at.moved else None,
            zorder=6,
        )


def _label(text: str, size: float, weight: str, ring: tuple[tuple[float, float], ...]) -> Label:
    """The room ``text`` takes around the middle of its capitals. Heights are those of a
    line of the default font; a letter may stand inside its box."""
    width = 72.0 * _text_width(text, size, weight) + 1.5
    return Label(width, 0.38 * size + 0.8, 0.62 * size + 0.8, ring, inside=weight == "bold")


def _status_handle(status: str, *, least: float = 0.0, casing: str | None = None) -> Artist:
    """The legend line of one status, as :func:`_draw_wires` draws it."""
    status_style = _STATUS_STYLES[status]
    judged = status not in _UNJUDGED
    wide = max(status_style.linewidth, least if judged else 0.0)
    line = _line2d_cls()(
        [0.0, 1.0],
        [0.0, 0.0],
        color=status_style.color,
        linestyle=status_style.linestyle,
        linewidth=wide,
        alpha=status_style.alpha,
    )
    _case([line], casing if judged else None, wide)
    return line


def _style_legend(legend: Legend, colors: _Theme) -> None:
    legend.get_frame().set_facecolor(colors.axes)
    legend.get_frame().set_edgecolor(colors.spine)
    for text in legend.get_texts():
        text.set_color(colors.text)


def _agent_handles(
    agents: tuple[Agent, ...], inks: Mapping[str, str] | None, casing: str | None
) -> tuple[list[Artist], list[str]]:
    """The agent entries of the two-run legend: the agents of :func:`_agent_legend`, or one
    entry per agent type when agents take the colour of their type."""
    if inks is not None:
        return _agent_legend(agents, inks, casing)
    kinds: dict[str, str] = {}
    for agent in agents:
        kinds.setdefault(agent.agent_type.value, _agent_color(agent, None))
    handles: list[Artist] = [
        _line2d_cls()([0.0, 1.0], [0.0, 0.0], color=colour, linewidth=1.4, solid_capstyle="round")
        for colour in kinds.values()
    ]
    return handles, list(kinds)


def _legend_columns(labels: Sequence[str]) -> int:
    """The most legend columns, up to ``_PAIR_COLUMNS``, that are not wider than the page."""
    widths = [_text_width(label, _PAIR_LEGEND_PT) + _PAIR_ENTRY_IN for label in labels]
    for columns in range(_PAIR_COLUMNS, 1, -1):
        # The split matplotlib makes; a column is as wide as its widest entry.
        split = np.array_split(np.asarray(widths, dtype=np.float64), columns)
        if sum(float(column.max()) for column in split if len(column)) <= _PAIR_PAGE_TEXT_IN:
            return columns
    return 1


def _fit(text: str, size: float, inches: float) -> float:
    """``size``, or the smaller size at which the widest line of ``text`` is ``inches`` wide:
    a text is never cut."""
    widest = max(_text_width(line, size) for line in text.split("\n"))
    return size if widest <= inches else size * inches / widest


def _text_width(line: str, size: float, weight: str = "normal") -> float:
    """The width in inches of one line at ``size`` points, from the glyphs of the font."""
    from matplotlib.font_manager import FontProperties
    from matplotlib.textpath import TextPath

    font = FontProperties(weight=weight)
    across = TextPath((0.0, 0.0), line, size, font).vertices[:, 0] if line.strip() else ()
    return float(max(across, default=0.0)) / 72.0


def _draw_map(
    axes: Axes,
    hdmap: HdMap,
    bounds: tuple[float, float, float, float],
    colors: _Theme,
    *,
    alpha: float | None = None,
) -> bool:
    drawn = False
    for item in hdmap.world_polylines(frozenset({LAYER_LANE_CENTRE, LAYER_ROAD_EDGE})):
        if not _overlaps(item, bounds):
            continue
        color = colors.lane if item.layer == LAYER_LANE_CENTRE else colors.edge
        axes.plot(
            [point[0] for point in item.xyz],
            [point[1] for point in item.xyz],
            color=color,
            linewidth=0.9 if item.layer == LAYER_LANE_CENTRE else 0.7,
            alpha=alpha,
            solid_capstyle="round",
            zorder=1,
        )
        drawn = True
    return drawn


def _axes(figure: Figure) -> Axes:
    return figure.add_subplot(1, 1, 1)


def _style_axes(axes: Axes, colors: _Theme) -> None:
    axes.set_facecolor(colors.axes)
    axes.grid(True, color=colors.grid, linewidth=0.4)
    axes.set_axisbelow(True)
    axes.tick_params(colors=colors.muted, labelsize=8)
    axes.title.set_color(colors.text)
    axes.xaxis.label.set_color(colors.text)
    axes.yaxis.label.set_color(colors.text)
    for spine in axes.spines.values():
        spine.set_color(colors.spine)


def _agent_color(agent: Agent, inks: Mapping[str, str] | None) -> str:
    if inks is not None:
        return inks.get(agent.agent_id, agent_palette.AGENT_FALLBACK)
    return _AGENT_COLORS.get(agent.agent_type.value, _AGENT_COLORS["other"])


def _class_color(category: str) -> str:
    known = _CLASS_COLORS.get(category)
    if known is not None:
        return known
    total = sum(ord(char) for char in category) % len(_FALLBACK)
    return _FALLBACK[total]


def _box_color(
    agent: Agent, annotation: Annotation, mode: str, inks: Mapping[str, str] | None
) -> str:
    if mode == "class":
        return _class_color(annotation.category)
    return _agent_color(agent, inks)


def _case(artists: Iterable[Artist], casing: str | None, linewidth: float) -> None:
    """Put an edge in the ``casing`` colour under each line; ``None`` leaves them as drawn.

    Only for artists without a face: the effect redraws the whole artist, face included.
    """
    if casing is None:
        return
    from matplotlib import patheffects

    width = linewidth + _CASING_PT
    for artist in artists:
        alpha = artist.get_alpha()
        if alpha is None:
            edge = patheffects.Stroke(linewidth=width, foreground=casing)
        else:
            # A line carries its opacity in its own colour, which the edge replaces, so a
            # dimmed line would otherwise get an edge at full strength.
            edge = patheffects.Stroke(linewidth=width, foreground=casing, alpha=alpha)
        artist.set_path_effects([edge, patheffects.Normal()])


def _agent_legend(
    agents: tuple[Agent, ...], inks: Mapping[str, str], casing: str | None
) -> tuple[list[Artist], list[str]]:
    """One entry per shown agent in palette-slot order; the grey agents share the last one."""
    shown = {agent.agent_id: agent for agent in agents}
    colours: list[str] = []
    labels: list[str] = []
    grey = 0
    for slot, agent_id in enumerate(inks):
        agent = shown.get(agent_id)
        if agent is None:
            continue
        if slot >= len(agent_palette.AGENT_PALETTE):
            grey += 1
            continue
        colours.append(inks[agent_id])
        labels.append(agent.display_name or agent.agent_id)
    if grey:
        colours.append(agent_palette.AGENT_FALLBACK)
        labels.append(f"+{grey} more (grey)")
    handles: list[Artist] = [
        _line2d_cls()([0.0, 1.0], [0.0, 0.0], color=colour, linewidth=1.4, solid_capstyle="round")
        for colour in colours
    ]
    _case(handles, casing, 1.4)
    return handles, labels


def _draw_overlay_boxes(
    axes: Axes,
    scene: Scene,
    time_us: int,
    agents: tuple[Agent, ...],
    hidden: frozenset[str],
    sensor: Sensor,
    mode: str,
    style: str,
    scale_u: float,
    scale_v: float,
    inks: Mapping[str, str] | None,
) -> int:
    shown = {agent.agent_id: agent for agent in agents}
    count = 0
    for annotation in scene.annotations:
        agent = shown.get(annotation.agent_id)
        if annotation.time_us != time_us or agent is None or annotation.category in hidden:
            continue
        try:
            projected = project_box(
                scene,
                annotation,
                sensor.agent_id,
                sensor.sensor_id,
                max_gap_us=0,
                camera_time_us=time_us,
            )
        except CoperceiveError:
            continue
        color = _box_color(agent, annotation, mode, inks)
        if style == "solid":
            face = [
                (corner.u_px * scale_u, corner.v_px * scale_v)
                for corner in projected.corners
                if corner.u_px is not None
                and corner.v_px is not None
                and corner.status is ProjectionStatus.IN_IMAGE
            ]
            if len(face) >= 3:
                axes.add_patch(
                    _polygon_cls()(
                        face,
                        closed=True,
                        facecolor=color,
                        edgecolor="none",
                        alpha=0.28,
                        zorder=2,
                    )
                )
        for start, end in _BOX_EDGES:
            first = projected.corners[start]
            second = projected.corners[end]
            if (
                first.u_px is None
                or first.v_px is None
                or second.u_px is None
                or second.v_px is None
            ):
                continue
            axes.plot(
                [first.u_px * scale_u, second.u_px * scale_u],
                [first.v_px * scale_v, second.v_px * scale_v],
                color=color,
                linewidth=1.2,
                solid_capstyle="round",
                zorder=3,
            )
        count += 1
    return count


def _draw_overlay_points(
    axes: Axes,
    scene: Scene,
    time_us: int,
    agents: tuple[Agent, ...],
    sensor: Sensor,
    scale_u: float,
    scale_v: float,
    inks: Mapping[str, str] | None,
) -> int:
    try:
        camera_from_world = transform(
            scene,
            sensor_frame(sensor.agent_id, sensor.sensor_id),
            world_frame(),
            time_us,
            max_gap_us=0,
        )
    except CoperceiveError as exc:
        raise PlotError("that camera has no pose at this sample") from exc
    shown = {agent.agent_id: agent for agent in agents}
    total = 0
    for cloud in scene.point_clouds:
        if cloud.time_us != time_us:
            continue
        agent = shown.get(cloud.agent_id)
        if agent is None:
            continue
        try:
            owner = scene.sensor(cloud.agent_id, cloud.sensor_id)
        except KeyError:
            continue
        if owner.modality is not Modality.LIDAR:
            continue
        try:
            decoded = _xyz(world_points(scene, cloud))
        except CoperceiveError:
            continue
        xs: list[float] = []
        ys: list[float] = []
        for point in decoded:
            projected = project_camera_point(camera_from_world.apply(point), sensor)
            if projected.status is not ProjectionStatus.IN_IMAGE:
                continue
            if projected.u_px is None or projected.v_px is None:
                continue
            xs.append(projected.u_px * scale_u)
            ys.append(projected.v_px * scale_v)
        if not xs:
            continue
        axes.scatter(xs, ys, s=8, c=_agent_color(agent, inks), linewidths=0, alpha=0.9, zorder=3)
        total += len(xs)
    return total


def _write(figure: Figure, dest: Path, fmt: str) -> tuple[int, int]:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if fmt == "svg":
        _canvas_svg_cls()(figure)
    else:
        _canvas_agg_cls()(figure)
    figure.savefig(dest, format=fmt)
    width, height = figure.canvas.get_width_height()
    return int(width), int(height)
