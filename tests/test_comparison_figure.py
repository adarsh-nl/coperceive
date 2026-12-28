# SPDX-License-Identifier: Apache-2.0
"""The figure of two evaluated runs: two bird's-eye panels and each run's AP per bin.

The runs are the synthetic set of ``tests/contribution_fixture.py``. At 0 us the ego's
ground truth is three cars, A at 10 m, B at 20 m and C at 30 m, and by hand:

    run A (clean)              A, B and C found, X a false positive
    run B (without car-b)      A and C found, B missed, X and Y false positives

Figures are read from the drawn artists here, and every expected number is compared with the
box comparison document built from the same files. Whether a reader can see the boxes is
measured on the pixels in tests/test_pair_legibility.py.
"""

from __future__ import annotations

import copy
import json
import zipfile
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from coperceive.app.server import create_app
from coperceive.cli import main
from coperceive.comparison_figure import (
    MAX_BINS,
    Bin,
    BinChart,
    ComparisonFigureError,
    choose_output,
    draw_bars,
    read_figure,
    run_bars,
    run_pair,
)
from coperceive.evaluation.box_comparison import build_box_comparison
from coperceive.evalview import EvalViewError, frame_rows
from coperceive.paper_export import (
    PaperExportError,
    PaperFrame,
    PaperInputs,
    PaperOptions,
    export_paper,
)
from coperceive.paper_plots import write_comparison_bars
from coperceive.plot import (
    PlotNotFound,
    PredictionDraw,
    prediction_draws,
    render_bev,
    render_bev_pair,
)
from coperceive.se3 import SE3
from coperceive.store import read_scene
from fastapi.testclient import TestClient
from matplotlib.cbook import is_math_text
from matplotlib.collections import PathCollection
from matplotlib.colors import to_hex
from matplotlib.figure import Figure
from matplotlib.lines import Line2D
from matplotlib.patches import Polygon, Rectangle
from matplotlib.text import Text

from tests.contribution_fixture import CLEAN, RUNS, SCENE, write_set
from tests.export_bytes import TIME_US, fixture_scene

OTHER = RUNS["car-b"]
STAMP = "2026-12-26T00:00:00Z"
HEADERS = {"X-Coperceive-Request": "1"}
PALETTE = json.loads(
    (Path(__file__).parents[1] / "coperceive" / "agent_palette.json").read_text(encoding="utf-8")
)


@pytest.fixture(scope="module")
def library(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The scene and its evaluated runs. Tests that change a file copy or rewrite their own."""
    base = tmp_path_factory.mktemp("pair")
    write_set(base / "scenes", base / "contribution.csv")
    return base / "scenes"


@pytest.fixture
def own_library(tmp_path: Path) -> Path:
    write_set(tmp_path / "scenes", tmp_path / "contribution.csv")
    return tmp_path / "scenes"


@pytest.fixture
def drawn(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Every matplotlib figure saved during the test, in order."""
    figures: list[Any] = []
    save: Callable[..., Any] = vars(Figure)["savefig"]

    def keep(figure: Figure, *args: Any, **options: Any) -> Any:
        if figure not in figures:
            figures.append(figure)
        return save(figure, *args, **options)

    monkeypatch.setattr(Figure, "savefig", keep)
    return figures


def _document(root: Path) -> Any:
    return build_box_comparison(root / "predictions", SCENE, CLEAN, OTHER)


def _figure(root: Path, time_us: int | None = 0, **choice: Any) -> Any:
    scene = read_scene(root / SCENE)
    return read_figure(root / "predictions", scene, SCENE, CLEAN, OTHER, time_us=time_us, **choice)


def _texts(axes: Any) -> list[str]:
    return [text.get_text() for text in axes.texts]


def _letters(panel: Any) -> list[str]:
    """The status letters of a panel. The names at the markers are the texts in italics."""
    return [text.get_text() for text in panel.texts if text.get_fontstyle() == "normal"]


def _names(panel: Any) -> dict[str, tuple[float, float]]:
    """What is written at the agents' markers, and the point it belongs to."""
    return {text.get_text(): text.xy for text in panel.texts if text.get_fontstyle() == "italic"}


def _legend(figure: Any) -> list[str]:
    (legend,) = figure.legends
    return [text.get_text() for text in legend.get_texts()]


# ---- the panels ------------------------------------------------------------------------


def test_each_panel_draws_its_runs_boxes_on_one_extent_under_one_legend(
    library: Path, tmp_path: Path, drawn: list[Any]
) -> None:
    figure = _figure(library)
    scene = read_scene(library / SCENE)
    result = render_bev_pair(
        scene, tmp_path / "pair.svg", figure.pair, bars=figure.bars, agent_colors="agent"
    )
    assert result.boxes == (4, 5)
    (made,) = drawn
    left, right = made.axes[:2]
    assert len(made.axes) == 4
    assert left.get_xlim() == right.get_xlim() == result.extent_m[:2]
    assert left.get_ylim() == right.get_ylim() == result.extent_m[2:]
    assert left.get_position().size == pytest.approx(right.get_position().size)
    for axes in (left, right):
        assert (axes.get_xlabel(), axes.get_ylabel()) == ("east (m)", "north (m)")
        assert axes.get_legend() is None
    assert left.get_title() == f"A: {CLEAN}\n3 true positives, 1 false positive, 0 misses"
    assert right.get_title() == f"B: {OTHER}\n2 true positives, 2 false positives, 1 miss"
    assert sorted(_letters(left)) == ["F", "T", "T", "T"]
    assert sorted(_letters(right)) == ["F", "F", "M", "T", "T"]

    # Each box is the stored row of the run, and each status has its own line style.
    body: Any = frame_rows(library / "predictions", CLEAN, SCENE, 0, compare=OTHER)
    styles: dict[str, set[str]] = {}
    for axes, rows, letters in (
        (left, body["rows"], "TF"),
        (right, body["compare"]["rows"], "TFM"),
    ):
        kept = [row for row in rows if (row["kind"], row["status"]) != ("gt", "tp")]
        boxes = [patch for patch in axes.patches if isinstance(patch, Polygon)]
        centres = {
            (round(float(xy[:4, 0].mean()), 3), round(float(xy[:4, 1].mean()), 3))
            for xy in (box.get_xy() for box in boxes)
        }
        assert len(boxes) == len(kept)
        assert centres == {(round(row["cx"], 3), round(row["cy"], 3)) for row in kept}
        for box, letter in zip(boxes, _letters(axes), strict=True):
            styles.setdefault(letter, set()).add(str(box.get_linestyle()))
        assert set(_letters(axes)) == set(letters)
    assert all(len(found) == 1 for found in styles.values())
    distinct = {style for found in styles.values() for style in found}
    assert len(distinct) == 3, "a line style per status"

    labels = _legend(made)
    assert labels[-5:] == [
        "T: true positive",
        "F: false positive",
        "M: miss",
        "AP of run A",
        "AP of run B",
    ]
    assert labels[:-5] == ["car-b", "ego", "rsu"]
    # The colour of an agent is not its only sign: each marker carries the legend's name.
    for axes in (left, right):
        assert _names(axes) == {"car-b": (0.0, 30.0), "ego": (0.0, 0.0), "rsu": (0.0, -30.0)}


def _with_long_names(scene: Any) -> Any:
    """The scene with long agent names, one agent at the left and one at the right side."""
    aside = {"rsu": -60.0, "car-b": 85.0}
    agents: list[Any] = []
    for agent in scene.agents:
        name = f"a roadside unit or car with a rather long name, {agent.agent_id}"
        poses = tuple(
            replace(
                pose,
                world_from_body=pose.world_from_body.translation(
                    aside.get(agent.agent_id, 0.0), pose.world_from_body.ty, 0.0
                ),
            )
            for pose in agent.poses
        )
        agents.append(replace(agent, display_name=name, poses=poses))
    return replace(scene, agents=tuple(agents))


@pytest.mark.parametrize(
    ("run_id", "all_counts", "long_names", "radius_m"),
    [
        ("model-b", False, False, None),
        ("a-long-run-id-" * 7, False, False, None),
        ("model-b", True, False, None),
        ("W" * 64, True, True, None),
        ("model-b", False, False, 25.0),
        ("W" * 64, True, True, 25.0),
    ],
)
def test_no_title_axis_legend_or_chart_runs_into_another(
    library: Path,
    tmp_path: Path,
    drawn: list[Any],
    run_id: str,
    all_counts: bool,
    long_names: bool,
    radius_m: float | None,
) -> None:
    """Measured on the drawn page: every part lies inside it and no two parts overlap."""
    figure = _figure(library)
    counted = _pair_with_all_counts().panels if all_counts else figure.pair.panels
    named = tuple(
        replace(panel, run_id=run_id, summary=count.summary)
        for panel, count in zip(figure.pair.panels, counted, strict=True)
    )
    pair = replace(figure.pair, panels=named)
    scene = read_scene(library / SCENE)
    if long_names:
        scene = _with_long_names(scene)
    options: dict[str, Any] = {} if radius_m is None else {"radius_m": radius_m}
    render_bev_pair(
        scene, tmp_path / "pair.png", pair, bars=figure.bars, agent_colors="agent", **options
    )
    (made,) = drawn
    renderer = made.canvas.get_renderer()
    parts = {f"axes {index}": axes.get_tightbbox(renderer) for index, axes in enumerate(made.axes)}
    parts["legend"] = made.legends[0].get_window_extent(renderer)
    title = next(text for text in made.texts if text.get_text().startswith(SCENE))
    parts["title"] = title.get_window_extent(renderer)
    width, height = made.canvas.get_width_height()
    for name, box in parts.items():
        assert 0 <= box.x0 < box.x1 <= width and 0 <= box.y0 < box.y1 <= height, (name, box)
    names = list(parts)
    for index, name in enumerate(names):
        for other in names[index + 1 :]:
            assert not parts[name].overlaps(parts[other]), (name, other, parts)
    for axes in made.axes[:2]:
        assert axes.get_title().startswith(("A: " + run_id, "B: " + run_id))
        panel = axes.get_window_extent(renderer)
        at_markers = [text for text in axes.texts if text.get_fontstyle() == "italic"]
        assert len(at_markers) == (3 if radius_m is None else 1)
        # In the crop the ego stands at the panel's side, and its two inch name is set against
        # it. Names are measured upright and drawn in italics, which takes a little more room.
        # The measured overrun is 0.14 pixels, of 200 in an inch; a larger one is a new fault.
        slack = 0.0 if radius_m is None else 0.25
        for text in at_markers:
            box = text.get_window_extent(renderer)
            assert panel.x0 - slack <= box.x0 < box.x1 <= panel.x1 + slack, text.get_text()
            assert panel.y0 <= box.y0 < box.y1 <= panel.y1, text.get_text()


def test_both_titles_have_the_size_the_longer_one_needs(
    library: Path, tmp_path: Path, drawn: list[Any]
) -> None:
    figure = _figure(library)
    scene = read_scene(library / SCENE)
    left, right = figure.pair.panels
    a, b = _pair_with_all_counts().panels
    counted = (replace(left, summary=a.summary), replace(right, summary=b.summary))
    long = (left, replace(right, run_id="W" * 64))
    for index, panels in enumerate((counted, long)):
        pair = replace(figure.pair, panels=panels)
        render_bev_pair(scene, tmp_path / f"{index}.png", pair)
    sizes = [[axes.title.get_fontsize() for axes in made.axes] for made in drawn]
    assert sizes[0] == [9, 9], "all five counts fit in two lines at the full size"
    assert sizes[1][0] == sizes[1][1] < 9


def test_dollar_signs_in_a_name_are_printed_and_not_read_as_a_formula(
    library: Path, tmp_path: Path, drawn: list[Any]
) -> None:
    figure = _figure(library)
    scene = read_scene(library / SCENE)
    name = "cost$lr_2$"
    agents = tuple(replace(agent, display_name=f"${agent.agent_id}$") for agent in scene.agents)
    pair = replace(
        figure.pair, panels=tuple(replace(panel, run_id=name) for panel in figure.pair.panels)
    )
    render_bev_pair(
        replace(scene, agents=agents), tmp_path / "pair.png", pair, agent_colors="agent"
    )
    (made,) = drawn
    texts = [str(text.get_text()) for text in made.findobj(Text)]
    assert not any(is_math_text(text) for text in texts)
    shown = [text.replace("\\$", "$") for text in texts]
    assert sum(name in text for text in shown) == 2
    assert shown.count("$ego$") == 3, "the legend and both markers"
    _pdf, svg = write_comparison_bars(replace(figure.bars, run_ids=(name, name)), tmp_path / "bars")
    written = svg.read_text(encoding="utf-8")
    assert f"A: {name}" in written and f"B: {name}" in written


def test_agents_take_the_palette_colour_or_the_colour_of_their_type(
    library: Path, tmp_path: Path, drawn: list[Any]
) -> None:
    figure = _figure(library)
    scene = read_scene(library / SCENE)
    for mode, theme in (("agent", "light"), ("type", "dark")):
        render_bev_pair(
            scene, tmp_path / f"{mode}.png", figure.pair, theme=theme, agent_colors=mode
        )
    by_agent, by_type = drawn
    slots = [str(colour).lower() for colour in PALETTE["slots"][:3]]
    for figure_drawn, expected in ((by_agent, slots), (by_type, ["#e67828", "#e67828"])):
        assert len(figure_drawn.axes) == 2, "no bars were asked for"
        for axes in figure_drawn.axes:
            trails = [to_hex(line.get_color()) for line in axes.lines]
            assert sorted(set(trails) & set(expected)) == sorted(set(expected))
    assert _legend(by_type)[:2] == ["vehicle", "infrastructure"]
    for axes in by_type.axes:
        assert set(_names(axes)) == {"vehicle", "infrastructure"}, "the legend's words"


def test_a_sample_that_is_not_recorded_is_refused(library: Path, tmp_path: Path) -> None:
    figure = _figure(library, time_us=7)
    assert [panel.rows for panel in figure.pair.panels] == [(), ()]
    with pytest.raises(PlotNotFound, match="7 is not a recorded sample"):
        render_bev_pair(read_scene(library / SCENE), tmp_path / "none.svg", figure.pair)
    assert not (tmp_path / "none.svg").exists()


def _hand_document() -> tuple[Any, Any, Any]:
    """A document, its output and the frame rows it was made from, one box per status."""

    def row(kind: str, number: int, status: str) -> dict[str, object]:
        return {
            "agent_id": "ego",
            "source": "fused",
            "kind": kind,
            "row": number,
            "status": status,
        }

    frame = {
        "time_us": 0,
        "ground_truth": [
            {"row": 0, "a": "tp", "b": "miss"},
            {"row": 1, "a": "ignored", "b": "absent"},
        ],
        "predictions": {"a": [{"row": 5, "status": "tp"}], "b": []},
        "counts": {
            "a": {"tp": 1, "fp": 0, "miss": 0, "ignored_gt": 1},
            "b": {"tp": 0, "fp": 0, "miss": 1, "ignored_gt": 0},
        },
    }
    output = {"agent_id": "ego", "source": "fused", "frames": [frame]}
    document = {
        "scene_id": "s",
        "runs": {"a": {"run_id": "one"}, "b": {"run_id": "two"}},
        "outputs": [output],
    }
    elsewhere = {**row("gt", 0, "miss"), "source": "single"}
    first = [row("gt", 0, "tp"), row("gt", 1, "ignored"), row("prediction", 5, "tp"), elsewhere]
    body = {"time_us": 0, "rows": first, "compare": {"rows": [row("gt", 0, "miss")]}}
    return document, output, body


def _pair_with_all_counts() -> Any:
    """Two panels whose text has all five counts, each with three digits."""
    document, output, body = _hand_document()
    (frame,) = output["frames"]
    frame["ground_truth"] = [
        {"row": number, "a": a, "b": b}
        for number, (a, b) in enumerate([("tp", "absent")] * 104 + [("absent", "tp")] * 104)
    ]
    frame["predictions"] = {"a": [], "b": []}
    counts = {"tp": 123, "fp": 118, "miss": 132, "ignored_gt": 122}
    frame["counts"] = {"a": counts, "b": counts}
    pair = run_pair(document, output, body)
    for panel in pair.panels:
        assert panel.summary.splitlines() == [
            "123 true positives, 118 false positives, 132 misses,",
            "122 ignored, 104 not evaluated in this run",
        ]
    return pair


def test_a_box_only_one_evaluation_holds_is_counted_and_a_matched_box_is_drawn_once() -> None:
    a, b = run_pair(*_hand_document()).panels
    assert [(row["kind"], row["row"]) for row in a.rows] == [("gt", 1), ("prediction", 5)]
    assert a.summary == "1 true positive, 0 false positives, 0 misses,\n1 ignored"
    assert [(row["kind"], row["row"]) for row in b.rows] == [("gt", 0)]
    assert b.summary == "0 true positives, 0 false positives, 1 miss,\n1 not evaluated in this run"


@pytest.mark.parametrize("change", ["status", "missing"])
def test_a_match_table_that_contradicts_the_document_is_never_drawn(change: str) -> None:
    document, output, body = _hand_document()
    if change == "status":
        body["compare"]["rows"][0]["status"] = "tp"
    else:
        body["compare"]["rows"] = []
    with pytest.raises(ComparisonFigureError, match="run `coperceive eval run two` again"):
        run_pair(document, output, body)


# ---- which output ----------------------------------------------------------------------


def test_the_output_is_the_one_named_or_the_one_the_viewer_opens_on() -> None:
    def document(*outputs: tuple[str, str]) -> Any:
        return {
            "scene_id": "s",
            "runs": {"a": {"run_id": "one"}, "b": {"run_id": "two"}},
            "outputs": [{"agent_id": agent, "source": source} for agent, source in outputs],
        }

    types = {"car": "vehicle", "air": "uav"}
    every = document(("air", "fused"), ("air", "single"), ("car", "fused"), ("car", "single"))

    def chosen(*args: Any, of: Any = every) -> tuple[str, str]:
        output = choose_output(of, types, *args)
        return output["agent_id"], output["source"]

    assert chosen() == ("car", "single")
    assert chosen("air") == ("air", "single")
    assert chosen(None, "fused") == ("air", "fused")
    assert chosen("car", "fused") == ("car", "fused")
    assert chosen(of=document(("air", "fused"), ("car", "fused"))) == ("air", "fused")
    with pytest.raises(ComparisonFigureError, match=r"agent rsu, source any.*air/fused, air/sing"):
        chosen("rsu")
    with pytest.raises(ComparisonFigureError, match="'one' and 'two' have no output in common"):
        chosen(of=document())


# ---- the bars --------------------------------------------------------------------------


def _bars_of(axes: Any) -> list[tuple[float, bool]]:
    """Height and "is hatched" of every bar, from left to right."""
    bars = [patch for patch in axes.patches if isinstance(patch, Rectangle)]
    bars.sort(key=lambda bar: bar.get_x())
    return [(float(bar.get_height()), bool(bar.get_hatch())) for bar in bars]


def test_the_bars_are_the_documents_ap_and_an_empty_bin_says_no_objects(
    library: Path, tmp_path: Path, drawn: list[Any]
) -> None:
    document = _document(library)
    (output,) = document["outputs"]
    figure = _figure(library)
    scene = read_scene(library / SCENE)
    render_bev_pair(scene, tmp_path / "pair.svg", figure.pair, bars=figure.bars)
    charts = drawn[0].axes[2:]
    assert document["runs"]["a"]["display_threshold"] == 0.5
    empty = 0
    for axes, name in zip(charts, ("distance", "occlusion"), strict=True):
        assert axes.get_ylabel() == "AP@0.5 (BEV)"
        lines = output["breakdowns"][name]
        expected = [
            (line["runs"][side]["ap"]["0.5"]["mean"], side == "b")
            for line in lines
            for side in ("a", "b")
            if line["runs"][side]["n_objects"]
        ]
        assert _bars_of(axes) == [(pytest.approx(value), hatched) for value, hatched in expected]
        ticks = [tick.get_text() for tick in axes.get_xticklabels()]
        assert ticks == [f"{line['bin']}\nn = {line['runs']['a']['n_objects']}" for line in lines]
        without = [line["bin"] for line in lines if not line["runs"]["a"]["n_objects"]]
        assert _texts(axes).count("no objects") == len(without)
        empty += len(without)
    assert empty > 0, "the fixture's boxes carry no visibility"
    assert "(m)" in charts[0].get_xlabel()
    assert "visible fraction" in charts[1].get_xlabel()


def _drawn_chart(*bins: Bin) -> Any:
    axes: Any = Figure().add_subplot(1, 1, 1)
    chart = BinChart("By distance", "distance (m)", bins)
    draw_bars(axes, chart, "AP@0.5 (BEV)", ink="#000000", paper="#ffffff")
    return axes


def test_an_ap_of_zero_is_a_labelled_bar_and_a_run_without_objects_is_not() -> None:
    axes = _drawn_chart(
        Bin("0-30m", (4, 4), (0.0, 0.25)),
        Bin("30-50m", (3, 0), (0.5, None)),
        Bin("50m+", (0, 0), (None, None)),
    )
    assert _bars_of(axes) == [(0.0, False), (0.25, True), (0.5, False)]
    assert sorted(_texts(axes)) == ["0.000", "0.250", "0.500", "no objects", "no objects"]
    ticks = [tick.get_text() for tick in axes.get_xticklabels()]
    assert ticks == ["0-30m\nn = 4", "30-50m\nA n = 3\nB n = 0", "50m+\nn = 0"]


def test_more_bins_than_a_chart_can_label_are_named_as_too_many() -> None:
    bins = tuple(Bin(str(index), (1, 1), (0.5, 0.5)) for index in range(MAX_BINS + 1))
    axes = _drawn_chart(*bins)
    assert _bars_of(axes) == []
    assert "6 bins, too many to draw" in _texts(axes)[0]
    assert len(_bars_of(_drawn_chart(*bins[:MAX_BINS]))) == 2 * MAX_BINS


def test_the_bars_use_the_first_threshold_when_the_display_threshold_has_no_ap(
    library: Path,
) -> None:
    document = copy.deepcopy(_document(library))
    document["runs"]["a"]["display_threshold"] = 0.9
    bars = run_bars(document, document["outputs"][0])
    first = min(document["thresholds"])
    assert bars.ap_label == f"AP@{first:g} (BEV)"


# ---- the command -----------------------------------------------------------------------


def _bev(root: Path, out: Path, *extra: str) -> list[str]:
    return ["export", "bev", str(root / SCENE), "--out", str(out), "--time-us", "0", *extra]


def test_export_bev_against_writes_the_figure_and_says_what_it_drew(
    library: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], drawn: list[Any]
) -> None:
    out = tmp_path / "pair.png"
    look = ("--colour-by", "agent", "--theme", "light")
    main(_bev(library, out, "--run", CLEAN, "--against", OTHER, *look))
    assert out.read_bytes().startswith(b"\x89PNG")
    said = capsys.readouterr().out
    assert f"wrote {out}" in said
    assert "output ego/fused boxes_a 4 boxes_b 5 outside_a 0 outside_b 0" in said
    assert len(drawn[0].axes) == 4, "two panels and two charts"

    # Within 25 m of the ego are A and B. C (30 m or 31 m) and X and Y (50 m) are farther.
    main(_bev(library, out, "--run", CLEAN, "--against", OTHER, *look, "--radius-m", "25"))
    assert "boxes_a 2 boxes_b 2 outside_a 2 outside_b 3" in capsys.readouterr().out
    titles = [axes.get_title().splitlines()[-2:] for axes in drawn[1].axes[:2]]
    assert titles == [
        ["not drawn, farther than 25 m:", "1 true positive, 1 false positive"],
        ["not drawn, farther than 25 m:", "1 true positive, 2 false positives"],
    ]
    assert "farther away: car-b, rsu" in drawn[1].texts[0].get_text()


@pytest.mark.parametrize(
    ("extra", "words"),
    [
        (("--against", OTHER), "add --run RUN"),
        (("--run", CLEAN, "--agent", "ego"), "add --against RUN"),
        (("--run", CLEAN, "--source", "fused"), "add --against RUN"),
        (("--run", CLEAN, "--radius-m", "20"), "add --against RUN"),
        (("--run", CLEAN, "--against", OTHER, "--radius-m", "0"), "number of metres above 0"),
        (("--run", CLEAN, "--against", OTHER, "--color", "class"), "--color class has no effect"),
        (("--run", CLEAN, "--against", OTHER, "--source", "single"), "ego/fused"),
        (("--run", CLEAN, "--against", "nobody"), "no run 'nobody'"),
    ],
)
def test_export_bev_refuses_a_request_it_cannot_draw(
    library: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    extra: tuple[str, ...],
    words: str,
) -> None:
    out = tmp_path / "pair.png"
    with pytest.raises(SystemExit) as caught:
        main(_bev(library, out, *extra))
    assert caught.value.code == 2
    assert words in capsys.readouterr().err
    assert not out.exists()


def _score_again(root: Path, run_id: str, config: str) -> None:
    path = root.parent / "eval.yaml"
    path.write_text(config, encoding="utf-8")
    main(["eval", "run", run_id, "--root", str(root), "--config", str(path)])


def test_runs_eval_compare_refuses_are_refused_with_its_sentence_everywhere(
    own_library: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _score_again(own_library, OTHER, "ranking_scope: pooled\n")
    capsys.readouterr()
    with pytest.raises(SystemExit):
        main(["eval", "compare", CLEAN, OTHER, "--root", str(own_library)])
    sentence = capsys.readouterr().err.strip()
    assert "different protocols" in sentence

    out = tmp_path / "pair.svg"
    with pytest.raises(SystemExit) as caught:
        main(_bev(own_library, out, "--run", CLEAN, "--against", OTHER))
    assert caught.value.code == 2
    assert capsys.readouterr().err.strip() == sentence
    assert not out.exists()

    dest = tmp_path / "paper.zip"
    with pytest.raises(PaperExportError) as refused:
        _export(own_library, dest, OTHER)
    assert str(refused.value).endswith(sentence)
    assert not dest.exists()

    reply = _post(own_library, against=OTHER)
    assert reply.status_code == 400
    assert reply.json()["detail"].endswith(sentence)


def test_a_config_difference_is_printed_and_goes_into_the_notes(
    own_library: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _score_again(own_library, OTHER, "score_threshold: 0.1\n")
    (note,) = _document(own_library)["notes"]
    assert note.startswith("note:")
    capsys.readouterr()
    main(_bev(own_library, tmp_path / "pair.svg", "--run", CLEAN, "--against", OTHER))
    assert note in capsys.readouterr().out.splitlines()
    manifest = _export(own_library, tmp_path / "paper.zip", OTHER)
    assert note in manifest["notes"]


# ---- the paper export ------------------------------------------------------------------

PAIR = {f"qualitative/{SCENE}_0_comparison.png", f"qualitative/{SCENE}_0_comparison.pdf"}
BARS = {f"figures/comparison_{SCENE}.pdf", f"figures/comparison_{SCENE}.svg"}


def _export(root: Path, dest: Path, against: str | None, dataset: str = "fixture") -> Any:
    frame = PaperFrame(root / SCENE, SCENE, 0, dataset_id=dataset)
    inputs = PaperInputs(
        run_id=CLEAN,
        predictions_root=root / "predictions",
        scenes_root=root,
        frames=(frame,),
        against=against,
    )
    return export_paper(dest, PaperOptions(qualitative=True), inputs, created_utc=STAMP)


def _members(path: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(path) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def test_a_second_run_only_adds_files_to_the_paper_export(library: Path, tmp_path: Path) -> None:
    alone = _export(library, tmp_path / "one.zip", None)
    both = _export(library, tmp_path / "two.zip", OTHER)
    one, two = _members(tmp_path / "one.zip"), _members(tmp_path / "two.zip")
    assert set(two) - set(one) == PAIR | BARS
    assert set(one) <= set(two)
    changed = {name for name in one if one[name] != two[name]}
    assert changed <= {"manifest.json", "notes.txt"}
    assert one["notes.txt"] == two["notes.txt"], "the two runs have no note"
    # Without a second run the manifest is what it was: no new key and one run.
    assert "box_comparison" not in alone["inputs"]
    assert alone["run_ids"] == [CLEAN]
    assert both["inputs"]["box_comparison"] == "present"
    assert both["run_ids"] == [CLEAN, OTHER]
    svg = two[f"figures/comparison_{SCENE}.svg"].decode("utf-8")
    for text in (f"A: {CLEAN}", f"B: {OTHER}", "no objects", "AP@0.5 (BEV)", "n = 4"):
        assert text in svg, text


def test_a_refused_dataset_gets_its_bars_and_never_its_frame(library: Path, tmp_path: Path) -> None:
    manifest = _export(library, tmp_path / "paper.zip", OTHER, dataset="OPV2V")
    names = set(_members(tmp_path / "paper.zip"))
    assert BARS <= names
    assert not any(name.startswith("qualitative/") for name in names)
    assert "Qualitative frames for OPV2V are not exported." in manifest["notes"]


def test_a_panel_that_cannot_be_written_is_noted_without_a_path_of_the_machine(
    library: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(*_args: Any, **_options: Any) -> None:
        raise OSError(28, "No space left on device", "/private/folder/pair.png")

    monkeypatch.setattr("coperceive.plot.render_bev_pair", full)
    manifest = _export(library, tmp_path / "paper.zip", OTHER)
    assert f"Two-run figure for {SCENE} at 0 was left out: OSError" in manifest["notes"]
    assert BARS <= set(_members(tmp_path / "paper.zip"))


def test_a_two_run_export_names_what_it_lacks(library: Path, tmp_path: Path) -> None:
    dest = tmp_path / "paper.zip"
    predictions = library / "predictions"
    drawing = PaperOptions(qualitative=True)
    cases = (
        (drawing, PaperInputs(against=OTHER), "needs the first run"),
        (
            PaperOptions(),
            PaperInputs(run_id=CLEAN, predictions_root=predictions, against=OTHER),
            "--qualitative",
        ),
        (
            drawing,
            PaperInputs(run_id=CLEAN, predictions_root=predictions, against=OTHER),
            "at least one frame",
        ),
        (drawing, PaperInputs(output_source="fused"), "name the second run too"),
        (drawing, PaperInputs(radius_m=20.0), "name the second run too"),
        (
            drawing,
            PaperInputs(run_id=CLEAN, predictions_root=predictions, against=OTHER, radius_m=-1.0),
            "number of metres above 0",
        ),
    )
    for options, inputs, words in cases:
        with pytest.raises(PaperExportError, match=words):
            export_paper(dest, options, inputs, created_utc=STAMP)
        assert not dest.exists()


def _post(root: Path, **fields: Any) -> Any:
    # Any on purpose: where the HTTP client's types are not installed its methods are
    # unknown to the type checker.
    client: Any = TestClient(create_app(root=root, token=None))
    frames = [{"scene_id": SCENE, "time_us": 0}]
    body = {"run_id": CLEAN, "qualitative": True, "frames": frames, **fields}
    return client.post(f"/api/scenes/{SCENE}/export/paper", headers=HEADERS, json=body)


@pytest.mark.parametrize("radius_m", [None, 25.0])
def test_the_command_and_the_app_write_the_same_two_run_figures(
    own_library: Path, tmp_path: Path, drawn: list[Any], radius_m: float | None
) -> None:
    fields = {"against": OTHER, "agent_id": "ego", "source": "fused", "agent_colors": "agent"}
    limit: dict[str, Any] = {} if radius_m is None else {"radius_m": radius_m}
    reply = _post(own_library, **fields, **limit)
    assert reply.status_code == 200, reply.text
    served = _members(own_library / reply.json()["path"])
    dest = tmp_path / "paper.zip"
    command = ["export", "paper", "--out", str(dest), "--run", CLEAN, "--against", OTHER]
    command += ["--predictions", str(own_library / "predictions"), "--scenes", str(own_library)]
    command += ["--qualitative", "--frames", json.dumps([{"scene_id": SCENE, "time_us": 0}])]
    command += [] if radius_m is None else ["--radius-m", str(radius_m)]
    main([*command, "--agent", "ego", "--source", "fused", "--colour-by", "agent"])
    panels = [made for made in drawn if made.axes[0].get_title().startswith("A: ")]
    assert len(panels) == 4, "PNG and PDF from the app and from the command"
    for made in panels:
        assert ("within 25 m of ego" in made.texts[0].get_text()) is (radius_m is not None)
    written = _members(dest)
    assert set(served) == set(written) and PAIR | BARS <= set(written)
    for name in PAIR | BARS:
        assert served[name] == written[name], name
    refused = _post(own_library, against=OTHER, source="single")
    assert refused.status_code == 400
    assert "ego/fused" in refused.json()["detail"]


def test_a_run_that_has_not_evaluated_the_scene_is_named_with_the_command(
    own_library: Path,
) -> None:
    (own_library / "predictions" / OTHER / SCENE / "metrics.json").unlink()
    with pytest.raises(EvalViewError, match=f"run `coperceive eval run {OTHER}`"):
        _figure(own_library)


# ---- the figure of one run -------------------------------------------------------------


def test_the_figure_of_one_run_has_no_letters_no_second_panel_and_its_own_legend(
    library: Path, tmp_path: Path, drawn: list[Any]
) -> None:
    """The bytes of the one-run figure are held to the frozen copy in
    tests/test_plot_agent_colours.py; this names what the two-run figure adds to it."""
    body: Any = frame_rows(library / "predictions", OTHER, SCENE, 0, compare=None)
    render_bev(
        read_scene(library / SCENE),
        tmp_path / "one.svg",
        time_us=0,
        predictions=prediction_draws(body["rows"]),
    )
    (figure,) = drawn
    (axes,) = figure.axes
    assert _texts(axes) == []
    assert figure.legends == []
    assert axes.get_legend() is not None


def _hexes(colours: Any) -> list[str]:
    return [to_hex(colour) for colour in colours]


def _widths(collection: Any) -> list[float]:
    return [float(width) for width in collection.get_linewidths()]


def _edge(effect: object) -> tuple[float, str]:
    """The width and the colour of the line a stroke effect draws."""
    return float(vars(effect)["_gc"]["linewidth"]), str(vars(effect)["_gc"]["foreground"])


def test_the_figure_of_one_run_keeps_its_agent_colours_edges_and_drawing_order(
    tmp_path: Path, drawn: list[Any]
) -> None:
    """The frozen copy of the module predates agent colours, so its byte comparison covers
    type colours only. This holds what the steps shared with the two-run figure draw in
    agent colours: sizes, opacity, edges and order, as they were before they were shared."""
    size, turn = (4.0, 2.0, 1.5), SE3.identity()
    rows = tuple(
        PredictionDraw((x, 0.0, 0.5), size, turn, status, "prediction")
        for x, status in ((18.0, "tp"), (24.0, "fp"))
    )
    scene = fixture_scene()
    for theme in ("light", "dark"):
        render_bev(
            scene,
            tmp_path / f"{theme}.svg",
            time_us=TIME_US,
            theme=theme,
            predictions=rows,
            agent_colors="agent",
        )
    # In the scene's order: vehicle, drone, mast. The mast has no pose at this sample.
    slots = [str(colour).lower() for colour in PALETTE["slots"][:3]]
    for figure, ink, edged in zip(drawn, ("#1c1f1a", "#e7e4da"), (True, False), strict=True):
        (axes,) = figure.axes
        made: list[Any] = [
            item
            for item in axes.get_children()
            if isinstance(item, (PathCollection, Line2D, Polygon))
        ]
        # Lidar, three trails, an outline and a heading for each of the six annotations at the
        # sample (vehicle and drone in turn), two rows, two markers.
        assert [type(item).__name__ for item in made] == [
            "PathCollection",
            *["Line2D"] * 3,
            *["Polygon", "Line2D"] * 6,
            *["Polygon"] * 2,
            *["PathCollection"] * 2,
        ]
        points, trails, boxes = made[0], made[1:4], made[4:16]
        statuses, markers = made[16:18], made[18:]
        assert (points.get_sizes().tolist(), points.get_alpha()) == ([6], 0.9)
        assert (points.get_zorder(), points.get_rasterized()) == (2, True)
        assert _hexes(points.get_facecolor()) == slots[:1]
        assert _widths(points) == [pytest.approx(0.3 if edged else 0.0)]
        if edged:
            assert _hexes(points.get_edgecolor()) == [ink]
        assert _hexes(trail.get_color() for trail in trails) == slots
        for trail in trails:
            look = (trail.get_linewidth(), trail.get_solid_capstyle(), trail.get_zorder())
            assert look == (1.4, "round", 3)
        # On the light theme a dark edge of 1.2 pt lies under every line in an agent's colour.
        for line, width in ((trails[0], 1.4), (boxes[0], 1.1), (boxes[1], 1.1)):
            effects = line.get_path_effects()
            assert len(effects) == (2 if edged else 0)
            if edged:
                assert _edge(effects[0]) == (pytest.approx(width + 1.2), ink)
        assert _hexes(box.get_edgecolor() for box in boxes[::2]) == slots[:2] * 3
        assert _hexes(row.get_edgecolor() for row in statuses) == ["#1fa3a3", "#e0a431"]
        assert [row.get_zorder() for row in statuses] == [4.5, 4.5]
        assert [_hexes(marker.get_facecolor()) for marker in markers] == [[c] for c in slots[:2]]
        for marker in markers:
            assert (marker.get_sizes().tolist(), marker.get_zorder()) == ([28], 5)
            assert _hexes(marker.get_edgecolor()) == [ink]
            assert _widths(marker) == [pytest.approx(0.6)]
