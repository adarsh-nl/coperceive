# SPDX-License-Identifier: Apache-2.0
# pyright: reportUnknownMemberType=false
"""What a figure of two evaluated runs shows, read from their box comparison document.

The document (``docs/spec/box-comparison.schema.json``) says which boxes each run found,
missed or added and holds each run's AP per distance and occlusion bin. It has no box
geometry, so :func:`run_pair` takes that from the match rows of the same two runs at the
sample (:func:`coperceive.evalview.frame_rows`) and joins them on the output, the time and
the row number, which is the key both files carry. Nothing is matched and no AP is computed
here: a row whose stored status is not the document's is an error, never a second verdict.

:func:`read_figure` is the one entry the command line and the paper export share.
:func:`coperceive.plot.render_bev_pair` draws the panels; :func:`draw_bars` draws one chart
of bars. The two runs are told apart in the bars by a filled and a hatched bar and not by a
colour, because every colour of the figure already names an agent or a status, and because
that reads in a greyscale print.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from coperceive.errors import CoperceiveError

if TYPE_CHECKING:
    from matplotlib.artist import Artist
    from matplotlib.axes import Axes

    from coperceive.model import Scene

SIDES = ("a", "b")
RUN_LETTERS = ("A", "B")
# The letter beside each box, and its meaning in the legend. The viewer's comparison block
# uses the same letters.
STATUS_LETTERS: dict[str, tuple[str, str]] = {
    "tp": ("T", "true positive"),
    "fp": ("F", "false positive"),
    "miss": ("M", "miss"),
    "ignored": ("I", "ignored ground truth"),
}
# One and many of each status, for the boxes that are counted instead of drawn.
_OUTSIDE_WORDS: dict[str, tuple[str, str]] = {
    "tp": ("true positive", "true positives"),
    "fp": ("false positive", "false positives"),
    "miss": ("miss", "misses"),
    "ignored": ("ignored", "ignored"),
}
MAX_BINS = 5
"""A chart holds at most this many bins: the values of more would run into each other."""

_BAR_WIDTH = 0.38
_HATCH = "////"


class ComparisonFigureError(CoperceiveError):
    """The figure of two runs cannot be drawn. The message is safe to show."""


@dataclass(frozen=True)
class RunPanel:
    """One run at one sample: its match rows to draw, and the text that counts them, which
    has a second line only for boxes that are ignored or not evaluated in this run."""

    run_id: str
    rows: tuple[Mapping[str, object], ...]
    summary: str


@dataclass(frozen=True)
class RunPair:
    """Run A and run B at one sample, for one output."""

    time_us: int
    agent_id: str
    source: str
    panels: tuple[RunPanel, RunPanel]


@dataclass(frozen=True)
class Bin:
    """One bin: objects and AP of run A and of run B. ``ap`` is ``None`` without objects."""

    label: str
    objects: tuple[int, int]
    ap: tuple[float | None, float | None]


@dataclass(frozen=True)
class BinChart:
    title: str
    xlabel: str
    bins: tuple[Bin, ...]


@dataclass(frozen=True)
class RunBars:
    """The bars of one output over the whole scene: by distance and by occlusion."""

    scene_id: str
    agent_id: str
    source: str
    run_ids: tuple[str, str]
    ap_label: str
    charts: tuple[BinChart, BinChart]


@dataclass(frozen=True)
class RunFigure:
    """Everything a figure of two runs draws. ``notes`` are the document's own lines, which
    say what else differs between the runs; the numbers are to be read with them."""

    bars: RunBars
    pair: RunPair | None
    notes: tuple[str, ...]


def read_figure(
    predictions: Path,
    scene: Scene,
    scene_id: str,
    run_a: str,
    run_b: str,
    *,
    time_us: int | None,
    agent_id: str | None = None,
    source: str | None = None,
) -> RunFigure:
    """The figure of ``run_a`` against ``run_b`` on one scene, from their stored results.

    ``time_us`` is the sample of the panels; ``None`` reads the bars alone. ``agent_id`` and
    ``source`` choose the output (:func:`choose_output`). Two runs ``eval compare`` refuses,
    and a scene one of them has not evaluated, are refused with its sentence.
    """
    from coperceive import evalview

    document = evalview.box_comparison(predictions, scene_id, run_a, run_b)
    types = {agent.agent_id: agent.agent_type.value for agent in scene.agents}
    output = choose_output(document, types, agent_id, source)
    pair = None
    if time_us is not None:
        body = evalview.frame_rows(predictions, run_a, scene_id, time_us, compare=run_b)
        pair = run_pair(document, output, body)
    notes = tuple(str(note) for note in _list(document, "notes"))
    return RunFigure(run_bars(document, output), pair, notes)


def choose_output(
    document: Mapping[str, Any],
    agent_types: Mapping[str, str],
    agent_id: str | None = None,
    source: str | None = None,
) -> Mapping[str, Any]:
    """The output of ``document`` to draw, among those both runs have.

    ``agent_id`` and ``source`` narrow the choice. What is left open follows the viewer: a
    vehicle's ``single`` output, else the first ``single`` one, else the first.
    """
    outputs = _list(document, "outputs")
    runs = document["runs"]
    names = f"runs {runs['a']['run_id']!r} and {runs['b']['run_id']!r}"
    if not outputs:
        raise ComparisonFigureError(
            f"{names} have no output in common on scene {document['scene_id']!r}, so there is "
            "nothing to set side by side; compare two runs that both have the same agent and "
            "source"
        )
    found = [
        item
        for item in outputs
        if agent_id in (None, item["agent_id"]) and source in (None, item["source"])
    ]
    if not found:
        wanted = f"agent {agent_id or 'any'}, source {source or 'any'}"
        listed = ", ".join(f"{item['agent_id']}/{item['source']}" for item in outputs)
        raise ComparisonFigureError(
            f"{names} have no common output for {wanted}; choose one both have "
            f"(agent/source): {listed}"
        )
    singles = [item for item in found if item["source"] == "single"]
    of_vehicle = [item for item in singles if agent_types.get(item["agent_id"]) == "vehicle"]
    return (of_vehicle or singles or found)[0]


def run_pair(
    document: Mapping[str, Any], output: Mapping[str, Any], body: Mapping[str, Any]
) -> RunPair:
    """The boxes of ``output`` in each run at the sample of ``body``.

    ``body`` is :func:`coperceive.evalview.frame_rows` of run A with run B as ``compare``.
    A true positive is drawn once, on the prediction; its ground-truth box is not drawn.
    A ground-truth box that one run's evaluation does not hold is left out of that panel and
    counted in its text. Ignored predictions and those under the score threshold are not in
    the document and are not drawn.
    """
    time_us = int(body["time_us"])
    frames = _list(output, "frames")
    frame = next((item for item in frames if item["time_us"] == time_us), None)
    first, second = (
        _panel(document, output, frame, side, _list(rows, "rows"), time_us)
        for side, rows in zip(SIDES, (body, body["compare"]), strict=True)
    )
    return RunPair(time_us, output["agent_id"], output["source"], (first, second))


def _panel(
    document: Mapping[str, Any],
    output: Mapping[str, Any],
    frame: Mapping[str, Any] | None,
    side: str,
    rows: Sequence[Mapping[str, Any]],
    time_us: int,
) -> RunPanel:
    run_id = str(document["runs"][side]["run_id"])
    if frame is None:
        return RunPanel(run_id, (), "no boxes at this sample")
    stored = {
        (row["kind"], row["row"]): row
        for row in rows
        if (row["agent_id"], row["source"]) == (output["agent_id"], output["source"])
    }
    truth = [("gt", box["row"], box[side]) for box in frame["ground_truth"]]
    wanted = [item for item in truth if item[2] in ("miss", "ignored")]
    wanted += [("prediction", box["row"], box["status"]) for box in frame["predictions"][side]]
    drawn: list[Mapping[str, object]] = []
    for kind, number, status in wanted:
        row = stored.get((kind, number))
        if row is None or row["status"] != status:
            raise ComparisonFigureError(
                f"run {run_id!r}: the match table and the stored outcomes of scene "
                f"{document['scene_id']!r} disagree at {time_us} µs, so its boxes cannot be "
                f"drawn; run `coperceive eval run {run_id}` again"
            )
        drawn.append(row)
    counts = frame["counts"][side]
    parts = [
        _count(counts["tp"], "true positive"),
        _count(counts["fp"], "false positive"),
        _count(counts["miss"], "miss", "misses"),
    ]
    more: list[str] = []
    if counts["ignored_gt"]:
        more.append(f"{counts['ignored_gt']} ignored")
    absent = sum(1 for item in truth if item[2] == "absent")
    if absent:
        more.append(f"{absent} not evaluated in this run")
    summary = ",\n".join(", ".join(line) for line in (parts, more) if line)
    return RunPanel(run_id, tuple(drawn), summary)


def check_radius(radius_m: float) -> None:
    """Refuse a radius that is not a distance."""
    if not (math.isfinite(radius_m) and radius_m > 0.0):
        raise ComparisonFigureError(
            f"the radius of a two-run figure is {radius_m:g}; give a number of metres above 0"
        )


def metres(radius_m: float) -> str:
    """The radius with every digit it has: a rounded one would not be the limit applied."""
    return f"{repr(float(radius_m)).removesuffix('.0')} m"


def outside_text(outside: Mapping[str, int], radius_m: float | None = None) -> str:
    """The text over a panel for the boxes it leaves out, by status in words (the legend
    explains only the letters that are drawn); empty when it leaves out none.

    With a radius the text is always there, so a panel never looks complete by silence, and
    the counts have a line of their own: every status can be among them."""
    counted = [
        _count(outside[status], *words)
        for status, words in _OUTSIDE_WORDS.items()
        if outside.get(status)
    ]
    where = "outside this view" if radius_m is None else f"farther than {metres(radius_m)}"
    if counted:
        gap = " " if radius_m is None else "\n"
        return f"not drawn, {where}:{gap}{', '.join(counted)}"
    return "" if radius_m is None else f"no box is {where}"


def _count(number: int, one: str, many: str | None = None) -> str:
    return f"{number} {one if number == 1 else many or one + 's'}"


def run_bars(document: Mapping[str, Any], output: Mapping[str, Any]) -> RunBars:
    """Each run's AP per bin of ``output``, at run A's display threshold when the bins have
    it and at the first threshold otherwise (what the viewer's tables open on)."""
    from coperceive.evaluation.report import overlap_tag

    breakdowns = output["breakdowns"]
    runs = document["runs"]
    held = [cell for name in ("distance", "occlusion") for cell in _list(breakdowns, name)]
    keys = sorted(held[0]["runs"]["a"]["ap"], key=float) if held else []
    display = runs["a"]["display_threshold"]
    key = next((item for item in keys if float(item) == display), keys[0] if keys else "")
    edges = [f"{float(edge):g}" for edge in _list(document, "visibility_edges")]
    named = f": heavy below {edges[0]}, clear from {edges[1]}" if len(edges) == 2 else ""
    return RunBars(
        scene_id=document["scene_id"],
        agent_id=output["agent_id"],
        source=output["source"],
        run_ids=(runs["a"]["run_id"], runs["b"]["run_id"]),
        ap_label=f"AP@{key} {overlap_tag(document['protocol'].get('criterion'))}",
        charts=(
            BinChart(
                "By distance, whole scene",
                "distance from the scene's reference agent (m)",
                _bins(breakdowns, "distance", key),
            ),
            BinChart(
                "By occlusion, whole scene",
                f"visible fraction of the box{named}",
                _bins(breakdowns, "occlusion", key),
            ),
        ),
    )


def _bins(breakdowns: Mapping[str, Any], name: str, key: str) -> tuple[Bin, ...]:
    found: list[Bin] = []
    for cell in _list(breakdowns, name):
        a, b = (cell["runs"][side] for side in SIDES)
        objects = (int(a["n_objects"]), int(b["n_objects"]))
        # A bin without objects has no AP: ``None`` here, "no objects" in the chart, never 0.
        ap = tuple(run["ap"][key]["mean"] if run["n_objects"] else None for run in (a, b))
        found.append(Bin(str(cell["bin"]), objects, (ap[0], ap[1])))
    return tuple(found)


def _list(holder: Mapping[str, Any], key: str) -> list[Any]:
    value = holder[key]
    return list(value)


def plain(text: str) -> str:
    """``text`` with its dollar signs escaped. A run or agent name may hold them, and matplotlib
    would read what stands between two as a formula."""
    return text.replace("$", r"\$")


def run_handles(ink: str, paper: str) -> tuple[Artist, Artist]:
    """The legend patches of run A (filled) and run B (hatched)."""
    from matplotlib.patches import Patch

    return (
        Patch(facecolor=ink, edgecolor=ink, linewidth=0.8),
        Patch(facecolor=paper, edgecolor=ink, linewidth=0.8, hatch=_HATCH),
    )


def draw_bars(axes: Axes, chart: BinChart, ap_label: str, *, ink: str, paper: str) -> None:
    """One chart: per bin the AP of run A (filled) beside that of run B (hatched).

    ``ink`` is the colour of bars and text, ``paper`` the ground behind them. Each bar
    carries its value and each bin its number of objects, per run when the runs differ. A
    bin without objects says ``no objects`` where its bar would be.
    """
    axes.set_title(chart.title, fontsize=9)
    axes.set_xlabel(chart.xlabel, fontsize=8)
    axes.set_ylabel(ap_label, fontsize=8)
    axes.set_ylim(0.0, 1.15)
    axes.set_yticks([0.0, 0.2, 0.4, 0.6, 0.8, 1.0])
    axes.grid(False, axis="x")
    if len(chart.bins) > MAX_BINS:
        axes.set_xticks([])
        text = (
            f"{len(chart.bins)} bins, too many to draw.\n"
            "`coperceive eval compare --box-comparison`\nwrites the number of every bin."
        )
        said = axes.text(0.5, 0.5, text, ha="center", va="center", color=ink, fontsize=8)
        said.set_transform(axes.transAxes)
        return
    ticks: list[str] = []
    for place, item in enumerate(chart.bins):
        a, b = item.objects
        ticks.append(f"{item.label}\nn = {a}" if a == b else f"{item.label}\nA n = {a}\nB n = {b}")
        if a == b == 0:
            _say(axes, place, "no objects", ink)
            continue
        for index, value in enumerate(item.ap):
            x = place + (index - 0.5) * (_BAR_WIDTH + 0.04)
            if value is None:
                _say(axes, x, "no objects" if item.objects[index] == 0 else "no AP", ink)
                continue
            axes.bar(
                [x],
                [value],
                width=_BAR_WIDTH,
                facecolor=paper if index else ink,
                edgecolor=ink,
                linewidth=0.8,
                hatch=_HATCH if index else None,
                zorder=3,
            )
            label = f"{value:.3f}"
            axes.text(x, value + 0.02, label, ha="center", va="bottom", color=ink, fontsize=6.5)
    axes.set_xticks(list(range(len(chart.bins))))
    axes.set_xticklabels(ticks, fontsize=7.5)
    axes.set_xlim(-0.6, max(len(chart.bins), 1) - 0.4)


def _say(axes: Axes, x: float, text: str, ink: str) -> None:
    axes.text(x, 0.03, text, rotation=90, ha="center", va="bottom", color=ink, fontsize=7)
