# SPDX-License-Identifier: Apache-2.0
"""Whether a reader can see the boxes of the two-run figure, measured on the drawn pixels.

The scene is a synthetic straight road, 180 m long, with three agents, a dense sweep around
each, and boxes in four lanes: some alone, some touching, some almost on top of each other.
A figure whose artists are all correct can still hide its boxes under the points, so these
tests read the PNG: the outline and the letter of every box must differ in luminance from
what surrounds them. Luminance is what a greyscale print keeps, so colour cannot help.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from coperceive.comparison_figure import ComparisonFigureError, RunPair, RunPanel
from coperceive.model import (
    SCHEMA_VERSION,
    Agent,
    AgentType,
    Clock,
    Modality,
    PointCloud,
    Scene,
    Sensor,
    StampedPose,
)
from coperceive.pair_layout import (
    PAGE_HEIGHT_IN,
    STACKED_IN,
    Label,
    arrange_panels,
    place_labels,
    rect_of,
)
from coperceive.plot import PlotError, render_bev_pair
from coperceive.se3 import SE3
from matplotlib.figure import Figure
from matplotlib.patches import Polygon
from PIL import Image, ImageDraw

pixels: Any = np  # numpy's overloads for arrays read from a picture are not fully typed

OUTLINE_CONTRAST = 3.0  # what WCAG 2.1 asks of a graphical object (1.4.11)
LETTER_CONTRAST = 4.5  # and of a text (1.4.3)
# The share of an outline that has to stand out: all of a solid line but for what a letter
# may cover, and of a dashed and a dotted one a little less than its dashes.
SHARE = {"T": 0.9, "F": 0.5, "M": 0.25}
CAR = (4.5, 2.0, 1.6)
POSITIONS = {"ego": (0.0, -1.8), "helper": (45.0, 1.8), "mast": (20.0, 12.0)}
# East, north, heading in degrees and the status in run A and in run B. "-": not there.
ROAD = (
    (-88.0, -5.4, 0.0, "miss", "miss"),
    (-80.0, 1.8, 180.0, "miss", "miss"),
    (-61.0, -1.8, 0.0, "tp", "miss"),
    (-52.0, 5.4, 180.0, "miss", "tp"),
    (-40.0, -5.4, 0.0, "tp", "tp"),
    (-33.0, -5.4, 0.0, "tp", "miss"),
    (-24.0, 1.8, 175.0, "tp", "tp"),
    (-12.0, -1.8, 0.0, "tp", "tp"),
    (-11.0, 1.8, 180.0, "miss", "fp"),
    (-10.4, 2.4, 172.0, "fp", "miss"),
    (9.0, -5.4, 0.0, "tp", "tp"),
    (9.5, -1.8, 0.0, "tp", "miss"),
    (17.0, 5.4, 180.0, "-", "fp"),
    (24.0, -1.8, 0.0, "tp", "tp"),
    (31.0, 1.8, 180.0, "tp", "tp"),
    (45.0, 1.8, 180.0, "tp", "tp"),
    (52.0, -5.4, 0.0, "fp", "miss"),
    (52.8, -4.6, 8.0, "miss", "fp"),
    (70.0, 5.4, 180.0, "tp", "miss"),
    (77.0, 1.8, 180.0, "miss", "miss"),
    (90.0, -1.8, 0.0, "miss", "miss"),
    (6.0, 95.0, 90.0, "ignored", "ignored"),
    (-5.0, -80.0, 90.0, "ignored", "ignored"),
    (62.0, -9.0, 0.0, "ignored", "ignored"),
)
LETTERS = {"tp": "T", "fp": "F", "miss": "M", "ignored": "I"}


def _cloud(agent_id: str, seed: int, count: int = 22_000) -> PointCloud:
    """Rings on the ground around the agent, as a spinning lidar leaves them, and scatter."""
    draw = np.random.default_rng(seed)
    turn = draw.uniform(0.0, 2.0 * math.pi, count)
    away = 2.5 * 1.14 ** draw.integers(0, 25, count) + draw.normal(0.0, 0.05, count)
    away[: count // 4] = draw.uniform(2.0, 60.0, count // 4)
    zeros = np.zeros(count)
    points = pixels.stack([away * np.cos(turn), away * np.sin(turn), zeros, zeros], axis=1)
    return PointCloud(agent_id, "lidar", 0, count, points.astype("<f4").tobytes())


def dense_scene() -> Scene:
    turn = SE3.identity()
    kinds = {"mast": AgentType.INFRASTRUCTURE}
    agents = tuple(
        Agent(
            name,
            kinds.get(name, AgentType.VEHICLE),
            tuple(
                StampedPose(step * 100_000, turn.translation(x + (name != "mast") * step, y, 0.0))
                for step in range(60)
            ),
        )
        for name, (x, y) in POSITIONS.items()
    )
    sensors = tuple(Sensor("lidar", name, Modality.LIDAR, turn) for name in POSITIONS)
    clouds = tuple(_cloud(name, seed) for seed, name in enumerate(POSITIONS))
    clock = Clock("us", "synthetic road")
    scene = Scene(SCHEMA_VERSION, "road", "world", clock, agents, sensors, (), ())
    return replace(scene, point_clouds=clouds)


def _row(x: float, y: float, heading: float, status: str) -> dict[str, object]:
    turn = SE3.from_rpy_deg(0.0, 0.0, heading)
    return {
        "kind": "gt" if status in ("miss", "ignored") else "prediction",
        "status": status,
        "center": [x, y, 0.8],
        "size_lwh": list(CAR),
        "pose": {"qw": turn.qw, "qx": turn.qx, "qy": turn.qy, "qz": turn.qz},
    }


def road_pair(boxes: Sequence[tuple[float, float, float, str, str]] = ROAD) -> RunPair:
    panels: list[RunPanel] = []
    for name, side in (("model-a", 3), ("model-b", 4)):
        rows = tuple(_row(*box[:3], str(box[side])) for box in boxes if box[side] != "-")
        count = Counter(str(row["status"]) for row in rows)
        text = f"{count['tp']} true positives, {count['fp']} false positives, "
        text += f"{count['miss']} misses,\n{count['ignored']} ignored"
        panels.append(RunPanel(name, rows, text))
    return RunPair(0, "ego", "fused", (panels[0], panels[1]))


@pytest.fixture(scope="module")
def scene() -> Scene:
    return dense_scene()


@pytest.fixture
def drawn(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    figures: list[Any] = []
    save: Callable[..., Any] = vars(Figure)["savefig"]

    def keep(figure: Figure, *args: Any, **options: Any) -> Any:
        figures.append(figure)
        return save(figure, *args, **options)

    monkeypatch.setattr(Figure, "savefig", keep)
    return figures


# ---- reading the pixels ----------------------------------------------------------------


def luminance(path: Path) -> Any:
    """Relative luminance (WCAG 2.1) of every pixel, the bottom row first."""
    with Image.open(path) as image:
        value = np.asarray(image.convert("RGB"), dtype=np.float64)[::-1] / 255.0
    linear = pixels.where(value <= 0.04045, value / 12.92, ((value + 0.055) / 1.055) ** 2.4)
    return linear @ np.array([0.2126, 0.7152, 0.0722])


def contrast(first: Any, second: Any) -> Any:
    high, low = np.maximum(first, second), np.minimum(first, second)
    return (high + 0.05) / (low + 0.05)


def parts(panel: Any) -> tuple[list[Any], list[Any], list[Any]]:
    """The box outlines of a panel in pixels, their letters, and the names at the markers."""
    boxes = [
        panel.transData.transform(patch.get_xy()[:4])
        for patch in panel.patches
        if isinstance(patch, Polygon)
    ]
    letters = [text for text in panel.texts if text.get_fontstyle() == "normal"]
    return boxes, letters, [text for text in panel.texts if text.get_fontstyle() == "italic"]


def _extent(text: Any, renderer: Any) -> Any:
    """The text itself, without the thin line that leads from it to its box."""
    from matplotlib.text import Text

    return Text.get_window_extent(text, renderer)


def backdrop(light: Any, figure: Any, panel: Any, dark_ink: bool) -> float:
    """The tone of points, map and grid that comes closest to the ink: the darkest percent of
    the panel on a light ground, the lightest one on a dark ground. Pixels near a box, a text,
    a marker or a trail are left out."""
    renderer, dot = figure.canvas.get_renderer(), figure.dpi / 72.0
    mask = Image.new("1", (light.shape[1], light.shape[0]))
    pen = ImageDraw.Draw(mask)
    area = panel.get_window_extent(renderer)
    pen.rectangle((area.x0 + dot, area.y0 + dot, area.x1 - dot, area.y1 - dot), fill=1)
    boxes, letters, names = parts(panel)
    paths = [[*map(tuple, box), tuple(box[0])] for box in boxes]
    for line in panel.lines:
        paths.append([tuple(at) for at in panel.transData.transform(line.get_xydata())])
    for text in (*letters, *names):
        x, y = panel.transData.transform(text.xy)
        paths.append([(x, y), (x + 0.1, y)])
        box = _extent(text, renderer)
        pen.rectangle((box.x0 - dot, box.y0 - dot, box.x1 + dot, box.y1 + dot), fill=0)
        paths.append([(x, y), ((box.x0 + box.x1) / 2, (box.y0 + box.y1) / 2)])
    for path in paths:
        pen.line(path, fill=0, width=round(7 * dot), joint="curve")
    tones = light[np.asarray(mask)]
    assert tones.size > 10_000
    return float(pixels.percentile(tones, 1 if dark_ink else 99))


def outline_share(light: Any, box: Any, tone: float, dot: float) -> float:
    """The share of an outline that stands out from ``tone`` by ``OUTLINE_CONTRAST``."""
    corners = [*box, box[0]]
    found: list[bool] = []
    reach = max(1, round(0.8 * dot))
    for start, end in zip(corners, corners[1:], strict=False):
        steps = max(2, int(math.dist(start, end)))
        for part in np.linspace(0.0, 1.0, steps, endpoint=False):
            x, y = (round(float(value)) for value in start + part * (end - start))
            around = light[y - reach : y + reach + 1, x - reach : x + reach + 1]
            found.append(bool(contrast(around, tone).max() >= OUTLINE_CONTRAST))
    return sum(found) / len(found)


def _grown(mask: Any, reach: int) -> Any:
    out = np.zeros_like(mask)
    for up in range(-reach, reach + 1):
        for across in range(-reach, reach + 1):
            out |= pixels.roll(mask, (up, across), axis=(0, 1))
    return out


def letter_contrast(light: Any, text: Any, renderer: Any, dark_ink: bool) -> float:
    """The contrast of a letter to the pixels right around its strokes: to the one tenth of
    them that is closest to the ink."""
    box = _extent(text, renderer)
    x0, x1, y0, y1 = (round(value) for value in (box.x0 - 4, box.x1 + 4, box.y0 - 4, box.y1 + 4))
    cut = light[y0:y1, x0:x1]
    ink = float(cut.min() if dark_ink else cut.max())
    strokes = np.abs(cut - ink) < 0.02
    ring = _grown(strokes, 3) & ~_grown(strokes, 1)
    return float(contrast(ink, pixels.percentile(cut[ring], 10 if dark_ink else 90)))


def measure(figure: Any, path: Path, dark_ink: bool) -> list[tuple[str, float, float]]:
    """Per box of both panels: its letter, the share of its outline that stands out from the
    panel's backdrop, and the contrast of its letter."""
    light = luminance(path)
    renderer, dot = figure.canvas.get_renderer(), figure.dpi / 72.0
    found: list[tuple[str, float, float]] = []
    for panel in figure.axes[:2]:
        tone = backdrop(light, figure, panel, dark_ink)
        boxes, letters, _names = parts(panel)
        for box, text in zip(boxes, letters, strict=True):
            share = outline_share(light, box, tone, dot)
            found.append((text.get_text(), share, letter_contrast(light, text, renderer, dark_ink)))
    return found


# ---- the tests -------------------------------------------------------------------------


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("colours", ["agent", "type"])
@pytest.mark.parametrize("radius_m", [None, 40.0])
def test_every_outline_and_letter_stands_out_from_a_dense_sweep(
    scene: Scene,
    tmp_path: Path,
    drawn: list[Any],
    theme: str,
    colours: str,
    radius_m: float | None,
) -> None:
    dest = tmp_path / f"road-{theme}-{colours}-{radius_m or 'all'}.png"
    options: Any = {} if radius_m is None else {"radius_m": radius_m}
    result = render_bev_pair(scene, dest, road_pair(), theme=theme, agent_colors=colours, **options)
    assert result.points > (40_000 if radius_m is None else 20_000)
    measured = measure(drawn[0], dest, dark_ink=theme == "light")
    assert len(measured) == sum(result.boxes)
    assert {letter for letter, _share, _contrast in measured} >= {"T", "F", "M"}
    for letter, share, ink in measured:
        assert ink >= LETTER_CONTRAST, (letter, ink)
        # An ignored box is drawn thin and grey on purpose; its letter says that it is there.
        assert letter == "I" or share >= SHARE[letter], (letter, share)


def test_a_car_is_large_enough_to_see_on_a_long_road(
    scene: Scene, tmp_path: Path, drawn: list[Any]
) -> None:
    result = render_bev_pair(scene, tmp_path / "road.png", road_pair())
    west, east, south, north = result.extent_m
    first, second = (axes.get_position() for axes in drawn[0].axes[:2])
    assert first.y0 > second.y1, "a road along east is drawn as two wide panels, A above B"
    assert first.width == pytest.approx(second.width)
    inches = drawn[0].get_figwidth() * first.width
    assert (east - west) / (north - south) > 3.0
    for axis in ("xaxis", "yaxis"):
        ticks = [list(getattr(axes, axis).get_ticklocs()) for axes in drawn[0].axes[:2]]
        assert ticks[0] == ticks[1] and len(ticks[0]) >= 3
    # Points on a page 10 in wide. In a square panel of half that width a car had 6.
    assert CAR[0] * 72.0 * inches / (east - west) >= 13.0


@pytest.mark.parametrize("radius_m", [None, 40.0])
def test_no_letter_or_name_covers_another_a_marker_or_leaves_its_panel(
    scene: Scene, tmp_path: Path, drawn: list[Any], radius_m: float | None
) -> None:
    render_bev_pair(
        scene, tmp_path / "road.png", road_pair(), agent_colors="agent", radius_m=radius_m
    )
    (figure,) = drawn
    renderer = figure.canvas.get_renderer()
    for panel in figure.axes[:2]:
        area = panel.get_window_extent(renderer)
        _boxes, letters, names = parts(panel)
        extents = [(text.get_text(), _extent(text, renderer)) for text in (*letters, *names)]
        for index, (text, box) in enumerate(extents):
            assert area.x0 <= box.x0 < box.x1 <= area.x1, text
            assert area.y0 <= box.y0 < box.y1 <= area.y1, text
            for other, second in extents[index + 1 :]:
                assert not box.overlaps(second), (text, other)
            for name in names:
                assert not box.contains(*panel.transData.transform(name.xy)), (text, "marker")


def _counts(rows: Sequence[Any]) -> Counter[str]:
    return Counter(str(row["status"]) for row in rows)


def _titles(figure: Any) -> list[list[str]]:
    return [axes.get_title().splitlines() for axes in figure.axes[:2]]


def test_ignored_boxes_do_not_shrink_the_view_and_the_ones_outside_are_counted(
    scene: Scene, tmp_path: Path, drawn: list[Any]
) -> None:
    pair = road_pair()
    result = render_bev_pair(scene, tmp_path / "road.svg", pair)
    west, east, south, north = result.extent_m
    for panel, axes, left_out, shown in zip(
        pair.panels, drawn[0].axes, result.outside, result.boxes, strict=True
    ):
        assert dict(left_out) == {"ignored": 2}, "every judged box is drawn"
        assert shown + 2 == len(panel.rows)
        boxes = [patch.get_xy() for patch in axes.patches if isinstance(patch, Polygon)]
        assert len(boxes) == shown
        for ring in boxes:
            assert west <= ring[:, 0].min() and ring[:, 0].max() <= east
            assert south <= ring[:, 1].min() and ring[:, 1].max() <= north
    for title in _titles(drawn[0]):
        assert title[-1] == "not drawn, outside this view: 2 I"


@pytest.mark.parametrize("radius_m", [12.5, 40.0, 95.0, 500.0])
def test_a_radius_draws_the_boxes_within_it_and_counts_every_other_one(
    scene: Scene, tmp_path: Path, drawn: list[Any], radius_m: float
) -> None:
    pair = road_pair()
    result = render_bev_pair(scene, tmp_path / "near.svg", pair, radius_m=radius_m)
    for side, panel in enumerate(pair.panels):
        # By hand: the distance of a box is that of its centre from the ego.
        distances = [math.dist(box[:2], POSITIONS["ego"]) for box in ROAD if box[3 + side] != "-"]
        beyond = [row for row, away in zip(panel.rows, distances, strict=True) if away > radius_m]
        assert dict(result.outside[side]) == dict(_counts(beyond))
        assert result.boxes[side] + len(beyond) == len(panel.rows)
        axes = drawn[0].axes[side]
        letters = Counter(text.get_text() for text in parts(axes)[1])
        left_out = {LETTERS[status]: count for status, count in result.outside[side].items()}
        everything = Counter(LETTERS[str(row["status"])] for row in panel.rows)
        assert letters + Counter(left_out) == everything, "drawn or counted, never neither"
        said = _titles(drawn[0])[side][-1]
        if beyond:
            listed = ", ".join(f"{left_out[key]} {key}" for key in "TFMI" if key in left_out)
            assert said == f"not drawn, farther than {radius_m:g} m: {listed}"
        else:
            assert said == f"no box is farther than {radius_m:g} m"
    assert drawn[0].axes[0].get_xlim() == drawn[0].axes[1].get_xlim()
    assert drawn[0].axes[0].get_ylim() == drawn[0].axes[1].get_ylim()


def test_a_radius_names_the_agents_beyond_it_and_enlarges_the_boxes(
    scene: Scene, tmp_path: Path, drawn: list[Any]
) -> None:
    pair = road_pair()
    whole = render_bev_pair(scene, tmp_path / "all.svg", pair)
    near = render_bev_pair(scene, tmp_path / "near.svg", pair, radius_m=30.0)
    west, east = near.extent_m[:2]
    assert east - west < 0.5 * (whole.extent_m[1] - whole.extent_m[0])
    assert near.points < whole.points
    title = drawn[1].texts[0].get_text().splitlines()
    assert title[1] == "within 30 m of ego; farther away: helper"
    for axes in drawn[1].axes[:2]:
        for points in axes.collections[0].get_offsets():
            assert math.dist(points, POSITIONS["ego"]) <= 30.0

    # An agent whose marker shows another name than its id is named by both.
    shown = {"ego": "Vehicle 1", "helper": "Vehicle 2", "mast": None}
    agents = tuple(replace(agent, display_name=shown[agent.agent_id]) for agent in scene.agents)
    renamed = replace(scene, agents=agents)
    render_bev_pair(renamed, tmp_path / "named.svg", pair, radius_m=30.0)
    title = drawn[2].texts[0].get_text().splitlines()
    assert title[1] == "within 30 m of Vehicle 1 (ego); farther away: Vehicle 2"


@pytest.mark.parametrize("radius_m", [0.0, -5.0, math.nan, math.inf])
def test_a_radius_that_is_no_distance_is_refused(
    scene: Scene, tmp_path: Path, radius_m: float
) -> None:
    with pytest.raises(ComparisonFigureError, match="number of metres above 0"):
        render_bev_pair(scene, tmp_path / "none.svg", road_pair(), radius_m=radius_m)
    assert not (tmp_path / "none.svg").exists()


def test_a_radius_around_an_agent_without_a_position_is_refused(
    scene: Scene, tmp_path: Path
) -> None:
    pair = replace(road_pair(), agent_id="nobody")
    with pytest.raises(PlotError, match="'nobody' has no position at this sample"):
        render_bev_pair(scene, tmp_path / "none.svg", pair, radius_m=20.0)


def test_only_ignored_boxes_are_still_all_drawn(scene: Scene, tmp_path: Path) -> None:
    pair = road_pair([box for box in ROAD if box[3] == "ignored"])
    result = render_bev_pair(scene, tmp_path / "ignored.svg", pair)
    assert result.boxes == (3, 3)
    assert [dict(side) for side in result.outside] == [{}, {}]


# ---- where the parts go ----------------------------------------------------------------


def _spread(wide: float, high: float) -> list[tuple[float, float]]:
    return [(0.0, 0.0), (wide, high)]


@pytest.mark.parametrize(
    ("window", "stacked"),
    [
        (_spread(190.0, 25.0), True),
        (_spread(25.0, 190.0), False),
        (_spread(80.0, 80.0), False),
        (_spread(0.0, 0.0), False),
        (_spread(900.0, 900.0), False),
    ],
)
def test_the_panels_take_the_shape_of_the_boxes_within_the_page(
    window: list[tuple[float, float]], stacked: bool
) -> None:
    room, row = 7.5, 1.0
    panels = arrange_panels(window, room, row)
    assert panels.stacked is stacked
    west, east, south, north = panels.bounds
    for x, y in window:
        assert west < x < east and south < y < north
    # One scale on both axes, and no more height than the page has.
    assert panels.width_in / (east - west) == pytest.approx(panels.height_in / (north - south))
    used = 2.0 * panels.height_in + row if panels.stacked else panels.height_in
    assert used <= room + 1e-9 < PAGE_HEIGHT_IN
    assert panels.points((west, south)) == (0.0, 0.0)
    assert panels.points((east, north)) == (
        pytest.approx(72.0 * panels.width_in),
        pytest.approx(72.0 * panels.height_in),
    )
    if stacked:
        assert panels.width_in == STACKED_IN and panels.left_in[0] == panels.left_in[1]


def test_texts_of_boxes_on_top_of_each_other_are_moved_apart_and_one_alone_is_not() -> None:
    def ring(x: float, y: float) -> tuple[tuple[float, float], ...]:
        return ((x, y), (x + 14.0, y), (x + 14.0, y + 6.0), (x, y + 6.0))

    rings = [ring(100.0 + shift, 50.0 + shift) for shift in (0.0, 0.5, 1.0, 1.5)]
    rings.append(ring(300.0, 50.0))
    labels = [Label(7.0, 3.5, 5.0, item) for item in rings]
    shapes = [rect_of(item) for item in rings]
    marker = (110.0, 115.0, 58.0, 63.0)
    places = place_labels(labels, [marker], shapes, (0.0, 400.0, 0.0, 100.0))
    rects = [marker, *(place.rect for place in places)]
    for index, one in enumerate(rects):
        for other in rects[index + 1 :]:
            apart = one[1] <= other[0] or other[1] <= one[0]
            assert apart or one[3] <= other[2] or other[3] <= one[2], (one, other)
    alone = places[-1]
    assert alone.at == (pytest.approx(307.0), pytest.approx(62.5))
    assert not alone.moved
    # A box with room for its letter holds it, whichever way it is turned.
    wide = ((0.0, 0.0), (40.0, 0.0), (40.0, 20.0), (0.0, 20.0))
    for corners in (wide, wide[::-1]):
        (inside,) = place_labels(
            [Label(7.0, 3.5, 5.0, corners, inside=True)], [], [rect_of(corners)], (0, 99, 0, 99)
        )
        assert inside.at == (pytest.approx(20.0), pytest.approx(10.0))


def test_a_text_without_a_free_place_is_still_placed_in_the_panel() -> None:
    ring = ((1.0, 1.0), (4.0, 1.0), (4.0, 4.0), (1.0, 4.0))
    labels = [Label(7.0, 3.5, 5.0, ring) for _ in range(6)]
    places = place_labels(labels, [], [rect_of(ring)], (0.0, 12.0, 0.0, 12.0))
    assert len(places) == 6
    for place in places:
        left, right, bottom, top = place.rect
        assert 0.0 <= left < right <= 12.0 and 0.0 <= bottom < top <= 12.0
