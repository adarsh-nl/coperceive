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

import matplotlib
import numpy as np
import pytest
from coperceive.comparison_figure import ComparisonFigureError, RunPair, RunPanel
from coperceive.hdmap.frame import FrameMap
from coperceive.hdmap.opendrive import LAYER_ROAD_EDGE, MapPolyline
from coperceive.hdmap.store import HdMap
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
from matplotlib.cbook import is_math_text
from matplotlib.figure import Figure
from matplotlib.patches import Circle, Polygon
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
    result = render_bev_pair(
        scene, dest, road_pair(), theme=theme, agent_colors=colours, radius_m=radius_m
    )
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
        assert title[-1] == "not drawn, outside this view: 2 ignored"


def _legend(figure: Any) -> list[str]:
    (legend,) = figure.legends
    return [text.get_text() for text in legend.get_texts()]


def test_the_legend_names_ignored_boxes_only_when_one_is_drawn(
    scene: Scene, tmp_path: Path, drawn: list[Any]
) -> None:
    entry = "I: ignored ground truth"
    near = [box for box in ROAD if box[3] != "ignored" or box[0] == 62.0]
    away = [box for box in ROAD if box[3] != "ignored" or box[0] != 62.0]
    results = [
        render_bev_pair(scene, tmp_path / f"{index}.svg", road_pair(boxes))
        for index, boxes in enumerate((near, away))
    ]
    # Both runs have ignored boxes in both figures; in the second one all are outside.
    assert [dict(side) for side in results[0].outside] == [{}, {}]
    assert [dict(side) for side in results[1].outside] == [{"ignored": 2}, {"ignored": 2}]
    judged = ["T: true positive", "F: false positive", "M: miss"]
    assert _legend(drawn[0])[-4:] == [*judged, entry]
    assert _legend(drawn[1])[-3:] == judged
    assert entry not in _legend(drawn[1])
    for figure, count in zip(drawn, (1, 0), strict=True):
        for panel in figure.axes[:2]:
            assert [text.get_text() for text in parts(panel)[1]].count("I") == count


def test_only_ignored_boxes_are_still_all_drawn(scene: Scene, tmp_path: Path) -> None:
    pair = road_pair([box for box in ROAD if box[3] == "ignored"])
    result = render_bev_pair(scene, tmp_path / "ignored.svg", pair)
    assert result.boxes == (3, 3)
    assert [dict(side) for side in result.outside] == [{}, {}]


# ---- the crop around an agent ----------------------------------------------------------

LETTERS = {"tp": "T", "fp": "F", "miss": "M", "ignored": "I"}
WORDS = {
    "tp": ("true positive", "true positives"),
    "fp": ("false positive", "false positives"),
    "miss": ("miss", "misses"),
    "ignored": ("ignored", "ignored"),
}


def _crop_line(figure: Any) -> str:
    """The second line of the page title."""
    (title,) = (text.get_text() for text in figure.texts if text.get_text().startswith("road at"))
    first, second = title.split("\n")
    assert first == "road at 0 µs, output ego/fused"
    return second


def _circles(axes: Any) -> list[Any]:
    return [patch for patch in axes.patches if isinstance(patch, Circle)]


def _renamed(scene: Scene, names: dict[str, str | None]) -> Scene:
    agents = tuple(replace(agent, display_name=names[agent.agent_id]) for agent in scene.agents)
    return replace(scene, agents=agents)


@pytest.mark.parametrize("radius_m", [12.5, 40.0, 95.0, 500.0])
def test_a_radius_draws_the_boxes_within_it_and_counts_every_other_one(
    scene: Scene, tmp_path: Path, drawn: list[Any], radius_m: float
) -> None:
    pair = road_pair()
    result = render_bev_pair(scene, tmp_path / "near.svg", pair, radius_m=radius_m)
    for side, panel in enumerate(pair.panels):
        # By hand: the distance of a box is that of its centre from the ego.
        distances = [math.dist(box[:2], POSITIONS["ego"]) for box in ROAD if box[3 + side] != "-"]
        beyond = Counter(
            str(row["status"])
            for row, away in zip(panel.rows, distances, strict=True)
            if away > radius_m
        )
        assert dict(result.outside[side]) == dict(beyond)
        assert result.boxes[side] + sum(beyond.values()) == len(panel.rows)
        letters = Counter(text.get_text() for text in parts(drawn[0].axes[side])[1])
        left_out = Counter({LETTERS[status]: count for status, count in beyond.items()})
        everything = Counter(LETTERS[str(row["status"])] for row in panel.rows)
        assert letters + left_out == everything, "drawn or counted, never neither"
        said = _titles(drawn[0])[side]
        if beyond:
            listed = [
                f"{beyond[key]} {many if beyond[key] > 1 else one}"
                for key, (one, many) in WORDS.items()
                if key in beyond
            ]
            assert said[-2:] == [f"not drawn, farther than {radius_m:g} m:", ", ".join(listed)]
        else:
            assert said[-1] == f"no box is farther than {radius_m:g} m"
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
    assert _crop_line(drawn[1]) == "within 30 m of ego; farther away: helper"
    for axes in drawn[1].axes[:2]:
        for points in axes.collections[0].get_offsets():
            assert math.dist(points, POSITIONS["ego"]) <= 30.0
        # The circle is shown, and the trails end at it.
        (circle,) = _circles(axes)
        assert (circle.get_center(), circle.get_radius()) == (POSITIONS["ego"], 30.0)
        assert len(axes.lines) == 2 and all(line.get_clip_path() for line in axes.lines)
    assert not _circles(drawn[0].axes[0])

    # An agent whose marker shows another name than its id is named by both.
    named = _renamed(scene, {"ego": "Vehicle 1", "helper": "Vehicle 2", "mast": None})
    render_bev_pair(named, tmp_path / "named.svg", pair, radius_m=30.0)
    assert _crop_line(drawn[2]) == "within 30 m of Vehicle 1 (ego); farther away: Vehicle 2"


def _road_edge(*places: tuple[float, float]) -> HdMap:
    """A map in the scene's own frame with one road edge through these places."""
    level = FrameMap(((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)), (0.0, 0.0, 0.0), False)
    points = tuple((east, north, 0.0) for east, north in places)
    edge = MapPolyline(LAYER_ROAD_EDGE, "1", None, None, None, None, points)
    return HdMap("synthetic", Path("none"), 1.0, "", level, {}, {}, (edge,))


def test_a_map_line_ends_at_the_circle(scene: Scene, tmp_path: Path, drawn: list[Any]) -> None:
    """Read from the pixels that change when the map is drawn: a line from the ego to a corner
    of the panel, which lies beyond the circle."""
    x, y = POSITIONS["ego"]
    pair = road_pair([(x + 20.0, y + 20.0, 0.0, "tp", "tp"), (x - 20.0, y - 20.0, 0.0, "fp", "fp")])
    options: dict[str, Any] = {"radius_m": 29.0, "points": False}
    bare = render_bev_pair(scene, tmp_path / "bare.png", pair, **options)
    west, _east, _south, north = bare.extent_m
    assert math.dist((west, north), (x, y)) > 30.0
    hdmap = _road_edge((x, y), (west, north))
    mapped = render_bev_pair(scene, tmp_path / "mapped.png", pair, hdmap=hdmap, **options)
    assert (bare.map_drawn, mapped.map_drawn) == (False, True)
    assert mapped.extent_m == bare.extent_m
    rows, columns = pixels.nonzero(luminance(bare.dest) != luminance(mapped.dest))
    changed = pixels.stack([columns + 0.5, rows + 0.5], axis=1)
    renderer, found = drawn[1].canvas.get_renderer(), 0
    for axes in drawn[1].axes[:2]:
        area = axes.get_window_extent(renderer)
        inside = changed[[bool(area.contains(*place)) for place in changed]]
        middle, rim = axes.transData.transform([(x, y), (x + 29.0, y)])
        reach = pixels.hypot(*(inside - middle).T).max()
        # Up to the circle, and not a pixel more than its soft edge.
        assert -3.0 <= reach - math.dist(middle, rim) <= 1.5
        found += len(inside)
    assert found == len(changed) > 0


def test_what_lies_exactly_on_the_circle_is_inside(
    scene: Scene, tmp_path: Path, drawn: list[Any]
) -> None:
    x, y = POSITIONS["ego"]
    pair = road_pair([(x + 12.5, y, 0.0, "tp", "miss"), (x, y - 12.5, 90.0, "fp", "tp")])
    at = render_bev_pair(scene, tmp_path / "at.svg", pair, radius_m=12.5)
    under = render_bev_pair(scene, tmp_path / "under.svg", pair, radius_m=math.nextafter(12.5, 0))
    assert (at.boxes, under.boxes) == ((2, 2), (0, 0))
    # The radius is printed in full: 12.5 would be another limit than the one applied.
    assert _crop_line(drawn[1]).startswith("within 12.499999999999998 m of ego; ")
    assert _titles(drawn[1])[0][-2] == "not drawn, farther than 12.499999999999998 m:"
    away = math.dist(POSITIONS["helper"], POSITIONS["ego"])
    render_bev_pair(scene, tmp_path / "agent.svg", pair, radius_m=away)
    render_bev_pair(scene, tmp_path / "less.svg", pair, radius_m=math.nextafter(away, 0))
    assert "farther away" not in _crop_line(drawn[2])
    assert _crop_line(drawn[3]).endswith("farther away: helper")


def test_a_radius_that_holds_only_its_agent_still_draws_that_agent(
    scene: Scene, tmp_path: Path, drawn: list[Any]
) -> None:
    pair = road_pair()
    result = render_bev_pair(
        scene, tmp_path / "alone.png", pair, agent_colors="agent", radius_m=0.5
    )
    assert result.boxes == (0, 0)
    assert [sum(side.values()) for side in result.outside] == [len(p.rows) for p in pair.panels]
    assert _crop_line(drawn[0]) == "within 0.5 m of ego; farther away: helper, mast"
    assert _legend(drawn[0]) == ["ego"]
    for axes in drawn[0].axes[:2]:
        assert [text.get_text() for text in axes.texts] == ["ego"]


@pytest.mark.parametrize("radius_m", [1e9, 1e308])
def test_a_huge_radius_shows_everything_and_has_no_circle(
    scene: Scene, tmp_path: Path, drawn: list[Any], radius_m: float
) -> None:
    pair = road_pair()
    result = render_bev_pair(scene, tmp_path / "huge.png", pair, radius_m=radius_m)
    assert result.boxes == tuple(len(panel.rows) for panel in pair.panels), "ignored ones too"
    assert result.points > 40_000
    assert "farther away" not in _crop_line(drawn[0])
    for axes, title in zip(drawn[0].axes, _titles(drawn[0]), strict=True):
        assert title[-1].startswith("no box is farther than 1")
        assert not _circles(axes) and len(axes.lines) == 3


def test_the_legend_of_a_crop_names_only_what_is_inside_it(
    scene: Scene, tmp_path: Path, drawn: list[Any]
) -> None:
    pair = road_pair(
        [
            (5.0, 5.4, 0.0, "tp", "tp"),
            (15.0, -5.4, 0.0, "tp", "fp"),
            (60.0, 1.8, 0.0, "miss", "miss"),
            (70.0, 1.8, 0.0, "ignored", "ignored"),
        ]
    )
    judged = ["T: true positive", "F: false positive"]
    for index, (colours, agents) in enumerate((("agent", ["ego"]), ("type", ["vehicle"]))):
        dest = tmp_path / f"{colours}.png"
        render_bev_pair(scene, dest, pair, agent_colors=colours, radius_m=17.0)
        assert _legend(drawn[index]) == [*agents, *judged]
        for title in _titles(drawn[index]):
            assert title[-2:] == ["not drawn, farther than 17 m:", "1 miss, 1 ignored"]
    # A radius that takes them in lists them, and the ignored box too, wherever it lies.
    render_bev_pair(scene, tmp_path / "wide.png", pair, agent_colors="agent", radius_m=80.0)
    assert _legend(drawn[2]) == [
        *["ego", "helper", "mast"],
        *judged,
        *["M: miss", "I: ignored ground truth"],
    ]


def test_an_agent_without_a_position_is_shown_while_its_trail_is_inside_and_else_named(
    scene: Scene, tmp_path: Path, drawn: list[Any]
) -> None:
    """The helper's first pose is taken away: at the sample it has a trail and no place."""
    agents = tuple(
        replace(agent, poses=agent.poses[1:]) if agent.agent_id == "helper" else agent
        for agent in scene.agents
    )
    late = replace(scene, agents=agents)
    for index, (radius_m, there) in enumerate(((30.0, False), (60.0, True))):
        render_bev_pair(
            late, tmp_path / f"{index}.png", road_pair(), agent_colors="agent", radius_m=radius_m
        )
        assert ("helper" in _legend(drawn[index])) is there
        # Nobody knows how far away it is, so it is not called farther away.
        said = "" if there else "; no position: helper"
        assert _crop_line(drawn[index]) == f"within {radius_m:g} m of ego{said}"
    # Beside an agent that is farther away, and as a number when the names do not fit.
    render_bev_pair(late, tmp_path / "both.svg", road_pair(), radius_m=15.0)
    assert _crop_line(drawn[2]) == "within 15 m of ego; farther away: mast; no position: helper"
    wide = _renamed(late, {"ego": None, "helper": "W" * 60, "mast": "W" * 60})
    render_bev_pair(wide, tmp_path / "wide.svg", road_pair(), radius_m=15.0)
    counted = "within 15 m of ego; farther away: 1 agent; no position: 1 agent"
    assert _crop_line(drawn[3]) == counted


HOSTILE = (
    "cost$lr_2$",
    "two\nlines\tand a tab",
    "\u202eright to left \x1b[31m",
    "<b>&amp;</b>",
    "\n",
    "x" * 5_000,
)


@pytest.mark.parametrize("count", [1, 6, 200])
def test_the_title_names_the_farther_agents_that_fit_and_counts_the_rest(
    scene: Scene, tmp_path: Path, drawn: list[Any], count: int
) -> None:
    ego, *others = scene.agents
    place = SE3.identity()
    names = HOSTILE if count > 1 else HOSTILE[-1:]
    crowd = tuple(
        Agent(
            f"far-{index}",
            AgentType.VEHICLE,
            (StampedPose(0, place.translation(300.0 + 5.0 * index, 0.0, 0.0)),),
            display_name=names[index % len(names)],
        )
        for index in range(count)
    )
    ego = replace(ego, display_name=HOSTILE[0] if count > 1 else None)
    busy = replace(scene, agents=(ego, *others, *crowd))
    render_bev_pair(busy, tmp_path / "busy.png", road_pair(), agent_colors="agent", radius_m=50.0)
    (figure,) = drawn
    line = _crop_line(figure)
    if count == 1:
        assert line == f"within 50 m of ego; farther away: {'x' * 59}…"
    else:
        cost = r"cost\$lr_2\$"
        start = f"within 50 m of {cost} (ego); farther away: "
        assert line.startswith(f"{start}{cost}, two lines and a tab")
        named, rest = line[len(start) :].rsplit(" and ", 1)
        assert int(rest.removesuffix(" more")) + named.count(", ") + 1 == count
    assert line.isprintable() and not is_math_text(line)
    (title,) = (text for text in figure.texts if text.get_text().endswith(line))
    assert title.get_fontsize() == 11, "many or long names do not make the title small"
    # The title keeps clear of the panels, and all lies on the page.
    renderer = figure.canvas.get_renderer()
    width, height = figure.canvas.get_width_height()
    page = [title.get_window_extent(renderer), figure.legends[0].get_window_extent(renderer)]
    page += [axes.get_tightbbox(renderer) for axes in figure.axes]
    for index, box in enumerate(page):
        assert 0 <= box.x0 < box.x1 <= width and 0 <= box.y0 < box.y1 <= height
        assert not any(box.overlaps(other) for other in page[index + 1 :])


def test_farther_agents_whose_names_do_not_fit_or_cannot_be_printed(
    scene: Scene, tmp_path: Path, drawn: list[Any]
) -> None:
    """The middle takes most of the line, or the shown name holds nothing to print."""
    blank = _renamed(scene, {"ego": None, "helper": "\x07\u200e", "mast": None})
    render_bev_pair(blank, tmp_path / "blank.svg", road_pair(), radius_m=30.0)
    assert _crop_line(drawn[0]) == "within 30 m of ego; farther away: helper"
    wide = _renamed(scene, {"ego": "W" * 60, "helper": "W" * 60, "mast": None})
    for index, (radius_m, words) in enumerate(((30.0, "1 agent"), (15.0, "2 agents"))):
        render_bev_pair(wide, tmp_path / f"{index}.svg", road_pair(), radius_m=radius_m)
        assert _crop_line(drawn[index + 1]).endswith(f" (ego); farther away: {words}")


@pytest.mark.parametrize("suffix", ["png", "svg", "pdf"])
def test_a_crop_drawn_twice_is_the_same_file(
    scene: Scene, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, suffix: str
) -> None:
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "0")
    monkeypatch.setitem(matplotlib.rcParams, "svg.hashsalt", "test")
    files = [tmp_path / f"{name}.{suffix}" for name in ("one", "two")]
    for dest in files:
        render_bev_pair(scene, dest, road_pair(), agent_colors="agent", radius_m=40.0)
    assert files[0].read_bytes() == files[1].read_bytes()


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
    assert not (tmp_path / "none.svg").exists()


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
