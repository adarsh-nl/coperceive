# SPDX-License-Identifier: Apache-2.0
"""``coperceive dataset diff``: the comparison document, the HTML report and both commands.

The roots are synthetic (``tests/dataset_stats_fixture.py``).
"""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import replace
from html import escape, unescape
from pathlib import Path
from typing import Any, cast

import pytest
from coperceive.cli import build_parser, main
from coperceive.dataset_stats import compute
from coperceive.dataset_stats.compare import (
    DIFF_NOTE,
    bin_labels,
    compare_stats,
    dump_diff,
    load_stats,
)
from coperceive.dataset_stats.compute import dataset_stats
from coperceive.dataset_stats.report import render_html
from coperceive.dataset_stats.spec import (
    DEFINITIONS,
    SHARED_APART,
    SIDECAR,
    DatasetStatsError,
    check_stats,
    dump_stats,
    write_text,
)
from coperceive.demo import create
from coperceive.model import AgentType
from coperceive.validate import Thresholds

from tests.dataset_stats_fixture import agreeing_scene, box, known_scene, write_root

# What a self-contained page must not have: an address, a script, or anything fetched.
FORBIDDEN = ("http", "//", "<script", "url(", "@import", "<link", "<img", "<iframe", "javascript:")
# The one line of the page that may hold "http": the policy that forbids every load and
# every script and allows only the page's own inline style.
POLICY = (
    '<meta http-equiv="Content-Security-Policy" '
    "content=\"default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; "
    "form-action 'none'\">"
)


def scanned(page: str) -> str:
    """The page in lower case, without its policy line, which must be there once."""
    assert page.count(POLICY) == 1
    return page.replace(POLICY, "").lower()


def stats(root: Path, *scenes: Any, label: str) -> dict[str, Any]:
    document = dataset_stats(write_root(root, *scenes), label=label)
    return cast(dict[str, Any], json.loads(dump_stats(document)))


def item(diff: dict[str, object], group: str, name: str, category: str | None = None) -> Any:
    rows = cast(list[dict[str, Any]], diff[group])
    found = [row for row in rows if row["name"] == name and row.get("class") == category]
    assert len(found) == 1, (group, name, category)
    return found[0]


def test_two_roots_with_the_same_scenes_do_not_differ(tmp_path: Path) -> None:
    first = stats(tmp_path / "a", known_scene(), agreeing_scene(), label="a")
    second = stats(tmp_path / "b", known_scene(), agreeing_scene(), label="b")
    diff = compare_stats([first, second])
    assert diff["format"] == "coperceive-dataset-diff"
    assert diff["format_version"] == 1
    assert diff["note"] == DIFF_NOTE
    assert diff["differing"] == []
    for row in [*cast(list[Any], diff["tables"]), *cast(list[Any], diff["measures"])]:
        assert row["identical"] is True
        for entry in row["datasets"]:
            assert entry["distance"] in (0.0, None)


def test_one_changed_box_height_is_the_only_difference(tmp_path: Path) -> None:
    first = stats(tmp_path / "a", known_scene(), label="a")
    second = stats(tmp_path / "b", known_scene(last_height=2.6), label="b")
    diff = compare_stats([first, second])
    assert diff["differing"] == ["box_height_m[car]"]
    height = item(diff, "measures", "box_height_m", "car")
    assert height["unit"] == "m"
    assert height["edges"] == [0, 0.5, 1, 1.5, 2, 2.5, 3, 3.5, 4, 5]
    assert height["bins"][4:7] == ["1.5–2", "2–2.5", "2.5–3"]
    reference, other = height["datasets"]
    # Four cars of 1.5 m against three of 1.5 m and one of 2.6 m.
    assert reference["counts"] == [0, 0, 0, 0, 4, 0, 0, 0, 0, 0, 0]
    assert other["counts"] == [0, 0, 0, 0, 3, 0, 1, 0, 0, 0, 0]
    assert other["shares"][4] == 0.75 and other["shares"][6] == 0.25
    assert other["share_differences"][4] == -0.25 and other["share_differences"][6] == 0.25
    assert sum(1 for value in other["share_differences"] if value != 0) == 2
    assert reference["distance"] == 0.0 and other["distance"] == 0.25
    assert other["summary"]["max"] == 2.6 and reference["summary"]["max"] == 1.5
    # Nothing else moved: the range, the classes and every other size are the same.
    assert item(diff, "measures", "object_range_m")["identical"] is True
    assert item(diff, "measures", "box_length_m", "car")["identical"] is True
    assert item(diff, "tables", "classes")["identical"] is True


def test_one_changed_agent_type_is_the_only_difference(tmp_path: Path) -> None:
    first = stats(tmp_path / "a", known_scene(), label="a")
    second = stats(tmp_path / "b", known_scene(unit_type=AgentType.OTHER), label="b")
    diff = compare_stats([first, second])
    assert diff["differing"] == ["agent_types"]
    types = item(diff, "tables", "agent_types")
    assert types["bins"] == ["infrastructure", "other", "vehicle"]
    assert [entry["counts"] for entry in types["datasets"]] == [[1, 0, 1], [0, 1, 1]]
    assert types["datasets"][1]["share_differences"] == [-0.5, 0.5, 0.0]
    assert types["datasets"][1]["distance"] == 0.5


def test_a_dataset_without_visibility_is_not_recorded_in_the_comparison(tmp_path: Path) -> None:
    seen = replace(
        known_scene(),
        annotations=(*known_scene().annotations, box("car-a", 200_000, (9.0, 0.0, 0.0))),
    )
    with_value = replace(
        seen,
        annotations=(
            *known_scene().annotations,
            box("car-a", 200_000, (9.0, 0.0, 0.0), visibility=0.8),
        ),
    )
    diff = compare_stats(
        [stats(tmp_path / "a", seen, label="a"), stats(tmp_path / "b", with_value, label="b")]
    )
    assert diff["differing"] == ["coverage.visibility"]
    visibility = item(diff, "coverage", "visibility")
    assert visibility["datasets"][0] == {
        "status": "not_recorded",
        "reason": "No box in these scenes has a visibility value.",
        "boxes": 6,
        "with_value": 0,
        "share": None,
    }
    assert visibility["datasets"][1]["status"] == "measured"
    assert visibility["datasets"][1]["share"] == 1 / 6
    page = render_html(diff)
    assert "not recorded: No box in these scenes has a visibility value." in page


def test_a_class_or_a_measure_one_dataset_lacks_has_no_numbers_there(tmp_path: Path) -> None:
    first = stats(tmp_path / "a", known_scene(), label="a")
    second = stats(tmp_path / "b", agreeing_scene(), label="b")
    diff = compare_stats([first, second])
    walker = item(diff, "measures", "box_height_m", "pedestrian")["datasets"]
    assert walker[0]["status"] == "measured"
    assert walker[1] == {
        "counts": None,
        "shares": None,
        "share_differences": None,
        "distance": None,
        "status": "not_recorded",
        "reason": "These scenes have no box of this class.",
        "left_out": 0,
        "summary": None,
    }
    centre = item(diff, "measures", "shared_track_centre_error_m")["datasets"]
    # The reference has no shared track, so there is nothing to subtract from.
    assert centre[0]["counts"] is None and centre[0]["status"] == "not_recorded"
    assert centre[1]["counts"] == [0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0]
    assert centre[1]["share_differences"] is None and centre[1]["distance"] is None
    assert "totals" in cast(list[str], diff["differing"])


def test_bin_labels_say_what_each_bin_holds() -> None:
    assert bin_labels((0, 10, 20), False) == ["< 0", "0–10", "10–20", "≥ 20"]
    assert bin_labels((0, 1, 2, 5), True) == ["< 0", "0", "1", "2–4", "≥ 5"]


def test_two_documents_with_one_label_stay_apart(tmp_path: Path) -> None:
    documents = [stats(tmp_path / str(index), known_scene(), label="same") for index in range(3)]
    diff = compare_stats(documents)
    labels = [entry["label"] for entry in cast(list[dict[str, Any]], diff["datasets"])]
    assert labels == ["same", "same (2)", "same (3)"]


def test_a_comparison_needs_two_checked_documents(tmp_path: Path) -> None:
    document = stats(tmp_path, known_scene(), label="a")
    with pytest.raises(DatasetStatsError, match="needs at least two statistics documents"):
        compare_stats([document])
    with pytest.raises(DatasetStatsError, match="Statistics document 2 is not a dataset stat"):
        compare_stats([document, {"format": "coperceive-failures"}])


# --- the HTML report --------------------------------------------------------------------


def comparison(tmp_path: Path) -> dict[str, object]:
    first = stats(tmp_path / "a", known_scene(), agreeing_scene(), label="first set")
    second = stats(tmp_path / "b", known_scene(last_height=2.6), label="second set")
    return compare_stats([first, second])


def test_the_report_is_one_self_contained_file(tmp_path: Path) -> None:
    page = render_html(comparison(tmp_path))
    assert page.startswith('<!DOCTYPE html>\n<html lang="en">')
    assert page.endswith("</html>\n")
    lowered = scanned(page)
    for token in FORBIDDEN:
        assert token not in lowered, token
    # The policy comes before anything it governs.
    assert page.index(POLICY) < page.index("<style>") < page.index("<body>")
    # No attribute that loads or runs anything; the only links are to places in the page.
    assert re.search(r"\s(src|srcset|action|on[a-z]+)\s*=", lowered) is None
    assert set(re.findall(r'href="([^"]*)"', page)) <= {
        f"#s{index}" for index in range(page.count("<h3 id="))
    }
    assert page.count("<style>") == 1 and "<svg " in page


def test_the_report_says_what_it_compares(tmp_path: Path) -> None:
    page = render_html(comparison(tmp_path))
    assert DIFF_NOTE in page
    assert "may be a small sample of each dataset" in page
    assert "Scenes compared: 2 for first set, 1 for second set." in page
    assert "The first dataset, first set, is the reference for every difference." in page


def test_the_report_reads_without_colour_and_follows_the_system_theme(tmp_path: Path) -> None:
    diff = comparison(tmp_path)
    page = render_html(diff)
    assert "@media (prefers-color-scheme: dark)" in page
    assert "color-scheme: light dark" in page
    charts = re.findall(r"<svg .*?</svg>", page, flags=re.DOTALL)
    measures = cast(list[Any], diff["measures"])
    # One chart per table and per measure; each names both datasets in words and has a
    # text alternative, so a bar never has to be told apart by its colour.
    assert len(charts) == 3 + len(measures)
    for chart in charts:
        assert ">first set</text>" in chart and ">second set</text>" in chart
        assert 'role="img" aria-label="' in chart
    # Every bar has its numbers in a tooltip, and every bin is in a table as well.
    assert page.count("<rect ") == page.count("<title>") - 1  # the page title is the other
    assert page.count("<details><summary>Every bin</summary>") == len(measures)
    height = page.split('Box height [car] <span class="muted">(box_height_m, m)</span>', 1)[1]
    assert "<td>75.0 %</td><td>-25.0</td>" in height.split("</details>", 1)[0]
    assert "second set, 2.5–3 m: values 1 (25.0 %)" in height.split("</svg>", 1)[0]
    assert "The last bar holds values of 5 m and above." in height.split("</details>", 1)[0]


def ranking(page: str) -> list[tuple[str, str]]:
    """The rows of "Where they differ most" of a two-dataset report: heading and cell."""
    table = page.split("<h2>Where they differ most</h2>", 1)[1].split("</table>", 1)[0]
    row = r'<tr><th scope="row"><a href="#s\d+">([^<]*)</a></th><td>([^<]*)</td></tr>'
    return re.findall(row, table)


def test_the_ranking_sets_one_sided_rows_above_the_rows_without_a_difference(
    tmp_path: Path,
) -> None:
    first = stats(tmp_path / "a", known_scene(), label="a")  # no shared track
    second = stats(tmp_path / "b", known_scene(last_height=2.6), agreeing_scene(), label="b")
    diff = compare_stats([first, second])
    page = render_html(diff)
    rows = ranking(page)
    cells = dict(rows)
    # Every count table and distribution but the adapters, which keeps its own table.
    assert len(rows) == 2 + len(cast(list[Any], diff["measures"]))
    assert "Adapters" not in cells and '<h3 id="s0">Adapters</h3>' in page
    assert cells["Centre error on shared tracks"] == "no values in one dataset"
    assert cells["Agents per scene"] == "0"
    assert float(cells["Box height [car]"]) > 0

    def group(cell: str) -> int:
        if cell == "no values in one dataset":
            return 1
        return 0 if cell not in ("0", "–") else 2

    groups = [group(cell) for _name, cell in rows]
    assert groups == sorted(groups) and set(groups) == {0, 1, 2}
    distances = [float(cell) for _name, cell in rows if group(cell) == 0]
    assert distances == sorted(distances, reverse=True)
    assert "Then come the rows marked: no values in one dataset." in page


def test_the_report_explains_its_bins_its_counts_and_a_single_class(tmp_path: Path) -> None:
    one_class = stats(tmp_path / "a", agreeing_scene(), label="a")  # every box is a car
    two_classes = stats(tmp_path / "b", known_scene(), label="b")
    page = render_html(compare_stats([one_class, two_classes]))
    assert "A bin a–b holds the values from a up to, but not including, b." in page
    assert "a bin names the values it holds, both ends included" in page
    single = "A dataset with a single class here may still hold several kinds of objects"
    assert page.count(single) == 1
    assert single not in render_html(compare_stats([two_classes, two_classes]))
    for name in ("totals", "adapters", "agent_types", "classes"):
        assert escape(DEFINITIONS[name]) in page, name
    # Headings and timing rows are in plain words, with the name of the field beside them.
    assert 'Object range <span class="muted">(object_range_m, m)</span>' in page
    assert 'Cross-agent misses <span class="muted">(cross_agent_misses)</span>' in page
    assert 'Nearest-pose limit, microseconds <span class="muted">(nearest_tolerance_us)' in page


def section(page: str, heading: str) -> str:
    """The part of the page from a heading to the next heading of its level."""
    return page.split(heading, 1)[1].split("<h3", 1)[0]


def test_every_number_in_the_report_names_its_dataset_and_its_unit(tmp_path: Path) -> None:
    page = render_html(comparison(tmp_path))
    height = section(page, 'Box height [car] <span class="muted">(box_height_m, m)</span>')
    for head in (
        "Values",
        "Left out",
        "Min (m)",
        "5 % (m)",
        "Median (m)",
        "95 % (m)",
        "Max (m)",
        "Distance from first, 0 to 1",
        "Bin (m)",
        "first set: values",
        "first set: share",
        "second set: values",
        "second set: share",
        "second set: share minus first, percentage points",
    ):
        assert f'<th scope="col">{head}</th>' in height, head
    assert "first set: share minus first" not in page  # the first is the reference
    assert ">Bin (m)</text>" in height  # under the bars as well
    for table, counted in (("Adapters", "scenes"), ("Agent types", "agents"), ("Classes", "boxes")):
        part = section(page, f">{table}</h3>")
        assert f'<th scope="col">first set: {counted}</th>' in part, table
        assert "first set, " in part and f": {counted} " in part, table  # the tooltips
    ranking_head = '<th scope="col">second set: distance from first, 0 to 1</th>'
    assert ranking_head in page.split("<h2>Where they differ most</h2>", 1)[1].split("<h2>")[0]
    # A count is written as a whole number: two agents in each scene of the first set.
    agents = section(page, 'Agents per scene <span class="muted">(agents_per_scene, agents)')
    assert '<th scope="col">Min (agents)</th>' in agents
    row = '<tr><th scope="row">first set</th><td>measured</td><td>2</td><td>0</td><td>2</td>'
    assert row in agents and "<td>2.00</td>" not in agents


# --- every number of the report against the comparison -----------------------------------
# The real-data verification job of this part uses ``report_sweep`` as well.

COUNTED = {"adapters": "scenes", "agent_types": "agents", "classes": "boxes"}
TIMING_KEYS = (
    "gap_factor",
    "sync_tolerance_us",
    "nearest_tolerance_us",
    "agents_timed",
    "intervals",
    "gaps",
    "missing_frames",
    "cross_agent_queries",
    "cross_agent_misses",
)
SUMMARY_KEYS = ("min", "p05", "median", "p95", "max")


def text_of(cell: str) -> str:
    """What a cell shows: its text without markup, unescaped."""
    return unescape(re.sub(r"<[^>]*>", "", cell)).strip()


def tables_in(fragment: str) -> list[list[list[str]]]:
    """Every table in ``fragment``: its rows, head row first, each a list of cell markup."""
    found: list[list[list[str]]] = []
    for table in re.findall(r"<table>(.*?)</table>", fragment, flags=re.DOTALL):
        rows = re.findall(r"<tr>(.*?)</tr>", table, flags=re.DOTALL)
        cell = r"<t[hd][^>]*>(.*?)</t[hd]>"
        found.append([re.findall(cell, row, flags=re.DOTALL) for row in rows])
    return found


def between(page: str, heading: str) -> str:
    """The part of the page from a level-2 heading to the next one."""
    return page.split(heading, 1)[1].split("<h2>", 1)[0]


def part_of(page: str, anchor: str) -> str:
    """The part of the page from the heading with this id to the next heading."""
    return re.split(r"<h[23][ >]", page.split(f'<h3 id="{anchor}">', 1)[1], maxsplit=1)[0]


def printed(cell: str, value: float | None, scale: float = 1.0) -> bool:
    """Does the cell show ``value`` times ``scale``, within the rounding it prints?"""
    text = text_of(cell).removesuffix(" %").replace(",", "")
    if value is None:
        return text == "–"
    if text == "0":
        return value == 0
    try:
        shown = float(text)
    except ValueError:
        return False
    if isinstance(value, int) and scale == 1:
        return shown == value
    mantissa, _, exponent = text.lower().partition("e")
    step = 10.0 ** (int(exponent or "0") - len(mantissa.partition(".")[2]))
    return abs(shown - value * scale) <= step / 2 * (1 + 1e-9) + 1e-12


class Sweep:
    """Printed cells checked against the comparison; every one that does not match is kept."""

    def __init__(self) -> None:
        self.checked = 0
        self.wrong: list[str] = []

    def number(self, where: str, cell: str, value: float | None, scale: float = 1.0) -> None:
        self.checked += 1
        if not printed(cell, value, scale):
            self.wrong.append(f"{where}: shows {text_of(cell)!r} for {value!r}")

    def same(self, where: str, shown: object, expected: object) -> None:
        self.checked += 1
        if shown != expected:
            self.wrong.append(f"{where}: shows {shown!r} for {expected!r}")


def check_bins(
    sweep: Sweep,
    where: str,
    table: list[list[str]],
    item: Mapping[str, Any],
    names: Sequence[str],
    counted: str,
    start: int,
) -> None:
    """A bin table from bin ``start`` on: its head, its bin labels and every cell."""
    head, *rows = table
    expected: list[str] = []
    for index, name in enumerate(names):
        expected += [f"{name}: {counted}", f"{name}: share"]
        expected += [f"{name}: share minus first, percentage points"] if index else []
    sweep.same(f"{where} head", [text_of(cell) for cell in head[1:]], expected)
    sweep.same(f"{where} bins", [text_of(row[0]) for row in rows], item["bins"][start:])
    for number, row in enumerate(rows, start=start):
        values: list[tuple[float | None, float]] = []
        for index, entry in enumerate(item["datasets"]):
            values.append((None if entry["counts"] is None else entry["counts"][number], 1.0))
            values.append((None if entry["shares"] is None else entry["shares"][number], 100.0))
            if index:
                differences = entry["share_differences"]
                values.append((None if differences is None else differences[number], 100.0))
        sweep.same(f"{where} bin {number} cells", len(row) - 1, len(values))
        for cell, (value, scale) in zip(row[1:], values, strict=False):
            sweep.number(f"{where} bin {item['bins'][number]}", cell, value, scale)


def check_chart(
    sweep: Sweep,
    where: str,
    part: str,
    item: Mapping[str, Any],
    names: Sequence[str],
    counted: str,
    start: int,
    unit: str | None,
) -> None:
    """The bars of one chart: one per dataset and bin with values, with that bin's count and
    share in its tooltip; the bars of one bin at one place, in bin order; and for a measure
    with edges, every edge written where its bin starts."""
    charts = re.findall(r"<svg .*?</svg>", part, flags=re.DOTALL)
    sweep.same(f"{where} charts", len(charts), 1)
    if not charts:
        return
    bar = r'<rect class="bar" x="([\d.]+)" y="[\d.]+" width="([\d.]+)" height="[\d.]+">'
    tips = [
        (float(x), float(width), unescape(tip))
        for x, width, tip in re.findall(bar + r"<title>(.*?)</title></rect>", charts[0])
    ]
    places: dict[int, set[tuple[float, float]]] = {}
    wanted = 0
    for name, entry in zip(names, item["datasets"], strict=True):
        for number in range(start, len(item["bins"])):
            if entry["shares"] is None or entry["counts"][number] == 0:
                continue
            wanted += 1
            label = item["bins"][number] if unit is None else f"{item['bins'][number]} {unit}"
            prefix = f"{name}, {label}: {counted} "
            found = [(x, width, tip) for x, width, tip in tips if tip.startswith(prefix)]
            sweep.same(f"{where} bars of {prefix!r}", len(found), 1)
            if len(found) != 1:
                continue
            x, width, tip = found[0]
            count, _, share = tip.removeprefix(prefix).partition(" (")
            sweep.number(f"{where} tooltip {prefix!r}", count, entry["counts"][number])
            share = share.removesuffix(")")
            sweep.number(f"{where} tooltip {prefix!r}", share, entry["shares"][number], 100.0)
            places.setdefault(number, set()).add((x, width))
    sweep.same(f"{where} bars", len(tips), wanted)
    counts = [len(at) for at in places.values()]
    sweep.same(f"{where} one place per bin", counts, [1] * len(places))
    lefts = [min(places[number])[0] for number in sorted(places)]
    sweep.same(f"{where} bins left to right", lefts, sorted(lefts))
    if item.get("whole", True):  # count tables and whole numbers have a label under each bar
        return
    text = r'<text class="quiet" x="([\d.]+)" y="[\d.]+" text-anchor="middle">([^<]*)</text>'
    ticks = {label: float(x) for x, label in re.findall(text, charts[0])}
    sweep.same(f"{where} ticks", list(ticks), [f"{edge:g}" for edge in item["edges"]])
    if list(ticks) != [f"{edge:g}" for edge in item["edges"]]:
        return
    edges = list(ticks.values())
    for number, at in places.items():
        x, width = min(at)
        # Bin 0 holds the values under the first edge: it ends where that edge is written.
        # Every other bin starts at the edge before it.
        tick, expected = (edges[0], x + width + 1) if number == 0 else (edges[number - 1], x - 1)
        sweep.same(f"{where} edge of bin {number}", abs(tick - expected) < 0.15, True)


def report_sweep(page: str, diff: Mapping[str, Any]) -> Sweep:
    """Every number in every table and tooltip of the report, against the comparison."""
    sweep = Sweep()
    datasets = diff["datasets"]
    names = [entry["label"] for entry in datasets]
    totals = tables_in(between(page, "<h2>What was compared</h2>"))[0]
    sweep.same("totals rows", len(totals) - 1, len(datasets))
    for row, entry in zip(totals[1:], datasets, strict=False):
        sweep.same("totals label", text_of(row[0]), entry["label"])
        for cell, key in zip(row[1:5], ("scenes", "samples", "agents", "boxes"), strict=True):
            sweep.number(f"totals {key}", cell, entry["totals"][key])
        sweep.number("totals unreadable", row[5], len(entry["unreadable"]))
    items = [*diff["tables"], *diff["measures"]]
    ranking = tables_in(between(page, "<h2>Where they differ most</h2>"))[0]
    ranked = [int(re.findall(r'href="#s(\d+)"', row[0])[0]) for row in ranking[1:]]
    kept = [index for index, item in enumerate(items) if item["name"] != "adapters"]
    sweep.same("ranked rows", sorted(ranked), kept)
    for row, index in zip(ranking[1:], ranked, strict=True):
        entries = items[index]["datasets"]
        for cell, entry in zip(row[1:], entries[1:], strict=True):
            if entry["distance"] is not None:
                sweep.number(f"ranking s{index}", cell, entry["distance"])
            elif (entry["shares"] is None) != (entries[0]["shares"] is None):
                sweep.same(f"ranking s{index}", text_of(cell), "no values in one dataset")
            else:
                sweep.same(f"ranking s{index}", text_of(cell), "–")
    for index, table in enumerate(diff["tables"]):
        part, counted = part_of(page, f"s{index}"), COUNTED[table["name"]]
        found = tables_in(part)
        sweep.same(f"{table['name']} tables", len(found), 1 if table["bins"] else 0)
        if table["bins"] and found:
            check_bins(sweep, table["name"], found[0], table, names, counted, 0)
            check_chart(sweep, table["name"], part, table, names, counted, 0, None)
    coverage = tables_in(between(page, "<h2>What the scenes record</h2>"))
    sweep.same("coverage tables", len(coverage), len(diff["coverage"]))
    for table, block in zip(coverage, diff["coverage"], strict=False):
        where = f"coverage {block['name']}"
        sweep.same(f"{where} rows", [text_of(row[0]) for row in table[1:]], names)
        for row, entry in zip(table[1:], block["datasets"], strict=False):
            status = entry["status"].replace("_", " ")
            sweep.same(f"{where} status", text_of(row[1]).split(":")[0], status)
            sweep.number(f"{where} with a value", row[2], entry["with_value"])
            sweep.number(f"{where} boxes", row[3], entry["boxes"])
            sweep.number(f"{where} share", row[4], entry["share"], 100.0)
    timing = tables_in(between(page, "<h2>Timing</h2>"))[0]
    sweep.same("timing head", [text_of(cell) for cell in timing[0][1:]], names)
    keys = [text_of(row[0]).rsplit("(", 1)[-1].rstrip(")") for row in timing[1:]]
    sweep.same("timing rows", keys, list(TIMING_KEYS))
    for entry in diff["timing"]["datasets"]:
        sweep.same("timing keys", sorted(entry), sorted(TIMING_KEYS))
    for row, key in zip(timing[1:], TIMING_KEYS, strict=False):
        for cell, entry in zip(row[1:], diff["timing"]["datasets"], strict=True):
            sweep.number(f"timing {key}", cell, entry[key])
    for number, measure in enumerate(diff["measures"], start=len(diff["tables"])):
        part = part_of(page, f"s{number}")
        where = measure["name"] + ("" if measure["class"] is None else f"[{measure['class']}]")
        heading = text_of(part.split("</h3>", 1)[0])
        sweep.same(f"{where} heading", f"({measure['name']}, {measure['unit']})" in heading, True)
        found = tables_in(part)
        sweep.same(f"{where} tables", len(found), 2)
        if len(found) != 2:
            continue
        summary, every_bin = found
        sweep.same(f"{where} summary rows", [text_of(row[0]) for row in summary[1:]], names)
        for row, entry in zip(summary[1:], measure["datasets"], strict=False):
            numbers: dict[str, Any] = entry["summary"] or {}
            status = entry["status"].replace("_", " ")
            sweep.same(f"{where} status", text_of(row[1]).split(":")[0], status)
            sweep.number(f"{where} values", row[2], numbers.get("count"))
            sweep.number(f"{where} left out", row[3], entry["left_out"])
            for cell, key in zip(row[4:9], SUMMARY_KEYS, strict=True):
                sweep.number(f"{where} {key}", cell, numbers.get(key))
            sweep.number(f"{where} distance", row[9], entry["distance"])
        # The bin under the first edge is shown when a dataset has a value there.
        under = any(entry["counts"] and entry["counts"][0] for entry in measure["datasets"])
        start = 0 if under else 1
        check_bins(sweep, where, every_bin, measure, names, "values", start)
        check_chart(sweep, where, part, measure, names, "values", start, measure["unit"])
    scenes = tables_in(between(page, "<h2>Scenes</h2>"))
    sweep.same("scene tables", len(scenes), len(datasets))
    for table, entry in zip(scenes, datasets, strict=False):
        ids = [row["scene_id"] for row in entry["scenes"]]
        sweep.same("scene ids", [text_of(row[0]) for row in table[1:]], ids)
        for row, scene in zip(table[1:], entry["scenes"], strict=False):
            for cell, key in zip(row[1:], ("samples", "agents", "boxes"), strict=True):
                sweep.number(f"scene {key}", cell, scene[key])
    return sweep


def test_every_number_in_the_report_equals_the_comparison(tmp_path: Path) -> None:
    first = stats(tmp_path / "a", known_scene(), agreeing_scene(), label="first set")
    second = stats(tmp_path / "b", known_scene(last_height=2.6), label="second set")
    third = stats(tmp_path / "c", agreeing_scene(), label="third set")  # no pedestrian
    diff = compare_stats([first, second, third])
    sweep = report_sweep(render_html(diff), diff)
    assert sweep.wrong == []
    assert sweep.checked > 1_000
    # The sweep finds one printed number, in a table or a tooltip, that is not the JSON's.
    page = render_html(diff)
    for cell, other in (
        ("<td>75.0 %</td>", "<td>75.1 %</td>"),
        ("(25.0 %)</title>", "(26.0 %)</title>"),
    ):
        assert cell in page
        assert len(report_sweep(page.replace(cell, other, 1), diff).wrong) == 1


def test_a_value_under_the_first_edge_keeps_its_bin_and_moves_the_edges(tmp_path: Path) -> None:
    usual = stats(tmp_path, known_scene(), label="usual")
    # Made by hand: a distance is never negative, so no scene gives a range under 0 m.
    under = json.loads(json.dumps(usual))
    under["label"] = "under"
    row = next(row for row in under["measures"] if row["name"] == "object_range_m")
    row["histogram"]["counts"][0] -= 1
    row["histogram"]["below"] += 1
    row["summary"].update({"min": -1.0, "p05": -1.0})
    diff = compare_stats([usual, check_stats(under)])
    page = render_html(diff)
    sweep = report_sweep(page, diff)
    assert sweep.wrong == []
    part = part_of(page, "s6")  # the three count tables, three distributions, the range
    assert part.startswith('Object range <span class="muted">(object_range_m, m)')
    every_bin = tables_in(part)[1]
    assert [text_of(row[0]) for row in every_bin[1:3]] == ["< 0", "0–10"]
    below = ["< 0", "0", "0.0 %", "1", "25.0 %", "+25.0"]
    assert [text_of(cell) for cell in every_bin[1]] == below
    bars = re.findall(r'<rect class="bar" x="([\d.]+)" y="[\d.]+" width="([\d.]+)"', part)
    under_zero = re.search(
        r'<rect class="bar" x="([\d.]+)" y="[\d.]+" width="([\d.]+)" height="[\d.]+">'
        r"<title>under, &lt; 0 m: values 1 \(25\.0 %\)</title>",
        part,
    )
    tick = re.search(r'x="([\d.]+)" y="[\d.]+" text-anchor="middle">0</text>', part)
    assert under_zero is not None and tick is not None
    # The bar under 0 m is the leftmost; the edge 0 is written where it ends, not at the left.
    left, width = float(under_zero.group(1)), float(under_zero.group(2))
    assert left == min(float(x) for x, _width in bars)
    assert abs(float(tick.group(1)) - (left + width + 1)) < 0.15
    # Without such a value the bin is left out and the edge 0 is at the left of the bars.
    plain = render_html(compare_stats([usual, usual]))
    assert '<th scope="row">&lt; 0</th>' not in part_of(plain, "s6")
    assert report_sweep(plain, compare_stats([usual, usual])).wrong == []


def test_the_comparison_document_has_the_fields_the_guide_names(tmp_path: Path) -> None:
    diff = cast(dict[str, Any], comparison(tmp_path))
    assert list(diff) == [
        "format",
        "format_version",
        "note",
        "datasets",
        "differing",
        "definitions",
        "tables",
        "coverage",
        "timing",
        "measures",
    ]
    assert [list(entry) for entry in diff["datasets"]] == [
        ["label", "totals", "scenes", "unreadable"]
    ] * 2
    entry_keys = ["counts", "shares", "share_differences", "distance"]
    for table in diff["tables"]:
        assert list(table) == ["name", "bins", "identical", "datasets"]
        assert [list(entry) for entry in table["datasets"]] == [entry_keys] * 2
        assert all(entry["counts"] is not None for entry in table["datasets"])
    for block in diff["coverage"]:
        assert list(block) == ["name", "definition", "identical", "datasets"]
        for entry in block["datasets"]:
            assert set(entry) == {"status", "reason", "boxes", "with_value", "share"}
    assert list(diff["timing"]) == ["definition", "datasets"]
    assert all(set(entry) == set(TIMING_KEYS) for entry in diff["timing"]["datasets"])
    for measure in diff["measures"]:
        assert list(measure) == [
            "name",
            "title",
            "class",
            "unit",
            "whole",
            "definition",
            "edges",
            "bins",
            "identical",
            "datasets",
        ]
        keys = [*entry_keys, "status", "reason", "left_out", "summary"]
        assert [list(entry) for entry in measure["datasets"]] == [keys] * 2
        edges, bins = measure["edges"], measure["bins"]
        assert len(bins) == len(edges) + 1
        assert bins[0] == f"< {edges[0]:g}" and bins[-1] == f"≥ {edges[-1]:g}"
        first = measure["datasets"][0]
        for entry in measure["datasets"]:
            assert entry["counts"] is None or len(entry["counts"]) == len(bins)
        if first["counts"] is not None:
            assert set(first["share_differences"]) == {0.0} and first["distance"] == 0.0
        else:
            assert all(entry["distance"] is None for entry in measure["datasets"])


@pytest.mark.parametrize(
    ("measure", "key", "value"),
    [
        ("object_range_m", "left_out", 3),
        ("shared_track_centre_error_m", "reason", SHARED_APART),
        ("shared_track_centre_error_m", "status", "not_applicable"),
    ],
)
def test_a_measure_with_the_same_counts_still_differs_by_what_was_left_out_or_why(
    tmp_path: Path, measure: str, key: str, value: object
) -> None:
    usual = stats(tmp_path, known_scene(), label="usual")
    other = json.loads(json.dumps(usual))
    other["label"] = "other"
    row = next(row for row in other["measures"] if row["name"] == measure)
    assert row[key] != value
    row[key] = value
    diff = compare_stats([usual, check_stats(other)])
    assert diff["differing"] == [measure]
    found = item(diff, "measures", measure)
    assert found["identical"] is False
    reference, changed = found["datasets"]
    assert reference["counts"] == changed["counts"] and changed[key] == value


def test_documents_computed_with_other_limits_are_not_compared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    usual = stats(tmp_path / "a", known_scene(), label="a")
    monkeypatch.setattr(compute, "Thresholds", lambda: Thresholds(nearest_tolerance_us=50_000))
    tighter = stats(tmp_path / "b", known_scene(), label="b")
    with pytest.raises(DatasetStatsError) as raised:
        compare_stats([usual, tighter])
    assert str(raised.value) == (
        "Statistics document 2 (b) was computed with other timing limits than document 1 "
        "(a): nearest_tolerance_us 1000000 and 50000, so their timing would not compare like "
        "with like. Run `coperceive dataset stats` again on both folders of scenes with the "
        "same version of coperceive, then compare the new files."
    )


@pytest.mark.parametrize(
    ("limit", "value"),
    [("gap_factor", 2.0), ("sync_tolerance_us", 1_000), ("nearest_tolerance_us", 50_000)],
)
def test_each_limit_that_differs_is_named_and_refused(
    tmp_path: Path, limit: str, value: float
) -> None:
    usual = stats(tmp_path, known_scene(), label="usual")
    other = json.loads(json.dumps(usual))
    other["label"] = "other"
    other["timing"][limit] = value
    check_stats(other)  # a valid document: only the comparison refuses it
    with pytest.raises(DatasetStatsError) as raised:
        compare_stats([usual, usual, other])
    message = str(raised.value)
    assert message.startswith("Statistics document 3 (other) was computed with other timing")
    assert f"than document 1 (usual): {limit} {usual['timing'][limit]} and {value}, so" in message
    assert "Run `coperceive dataset stats` again on both folders of scenes" in message


def test_diff_refuses_another_version_and_other_limits_with_what_to_do(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    good, newer, other = tmp_path / "good.json", tmp_path / "newer.json", tmp_path / "other.json"
    root = write_root(tmp_path / "a", known_scene())
    main(["dataset", "stats", str(root), "--label", "a", "--out", str(good)])
    document = json.loads(good.read_text(encoding="utf-8"))
    newer.write_text(json.dumps({**document, "format_version": 2}), encoding="utf-8")
    document["timing"]["gap_factor"] = 3.0
    other.write_text(json.dumps(document), encoding="utf-8")
    capsys.readouterr()
    page = tmp_path / "report.html"
    for second, expected in (
        (newer, f"{newer} has format version 2. This coperceive reads version 1. Make it again"),
        (other, "was computed with other timing limits than document 1 (a): gap_factor 1.5 and"),
    ):
        with pytest.raises(SystemExit) as raised:
            main(["dataset", "diff", str(good), str(second), "--html", str(page)])
        assert raised.value.code == 1
        err = capsys.readouterr().err
        assert err.startswith("coperceive dataset diff: ") and expected in err, err
    assert not page.exists()


def test_diff_refuses_an_output_that_would_replace_an_input(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = write_root(tmp_path / "a", known_scene())
    other = tmp_path / "other.json"
    main(["dataset", "stats", str(root)])
    main(["dataset", "stats", str(root), "--out", str(other)])
    before = other.read_bytes(), (root / SIDECAR).read_bytes()
    capsys.readouterr()
    for outputs in (
        ["--json", str(other)],
        ["--html", str(root / SIDECAR)],
        ["--html", str(tmp_path / "same"), "--json", str(tmp_path / "x" / ".." / "same")],
    ):
        with pytest.raises(SystemExit) as raised:
            main(["dataset", "diff", str(root), str(other), *outputs])
        assert raised.value.code == 2
        assert capsys.readouterr().err == (
            "coperceive dataset diff: an output would replace a statistics file being "
            "compared or the other output. Pass --html and --json files of their own.\n"
        )
    assert (other.read_bytes(), (root / SIDECAR).read_bytes()) == before
    assert not (tmp_path / "same").exists()


def test_diff_refuses_an_output_that_is_a_hard_link_to_an_input_or_the_other_output(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = write_root(tmp_path / "a", known_scene())
    other, page = tmp_path / "other.json", tmp_path / "page.html"
    main(["dataset", "stats", str(root)])
    main(["dataset", "stats", str(root), "--out", str(other)])
    page.write_text("an earlier report\n", encoding="utf-8")
    to_input, to_page = tmp_path / "to-input.json", tmp_path / "to-page.json"
    os.link(other, to_input)
    os.link(page, to_page)
    before = other.read_bytes(), page.read_bytes()
    capsys.readouterr()
    for outputs in (["--json", str(to_input)], ["--html", str(page), "--json", str(to_page)]):
        with pytest.raises(SystemExit) as raised:
            main(["dataset", "diff", str(root), str(other), *outputs])
        assert raised.value.code == 2
        err = capsys.readouterr().err
        assert "an output would replace a statistics file being compared" in err
    assert (other.read_bytes(), page.read_bytes()) == before


def test_a_scene_id_and_a_label_utf8_cannot_hold_reach_the_comparison_and_the_report(
    tmp_path: Path,
) -> None:
    root = write_root(tmp_path / "root", known_scene())
    manifest = root / "alpha" / "manifest.json"
    loaded = json.loads(manifest.read_text(encoding="utf-8"))
    loaded["scene_id"] = "half\ud800pair"  # valid JSON, and not a character UTF-8 can hold
    manifest.write_text(json.dumps(loaded), encoding="utf-8")
    document = dataset_stats(root, label="raw\udcffbyte")  # an undecodable byte from a shell
    out, page, joined = tmp_path / "stats.json", tmp_path / "report.html", tmp_path / "diff.json"
    write_text(out, dump_stats(document))
    again = load_stats(out)
    diff = compare_stats([again, again])
    write_text(page, render_html(diff))
    write_text(joined, dump_diff(diff))
    # The comparison JSON reads back unchanged; the report shows the escape as text.
    assert json.loads(joined.read_text(encoding="utf-8")) == json.loads(json.dumps(diff))
    text = page.read_text(encoding="utf-8")
    assert "half\\ud800pair" in text and "raw\\udcffbyte (2)" in text


def test_hostile_scene_ids_class_names_and_labels_are_escaped(tmp_path: Path) -> None:
    hostile_class = '"><img src=x onerror=alert(1)>'
    scene_id = "<script>alert(1)</script>"
    bad = replace(
        known_scene(),
        scene_id=scene_id,
        annotations=(box("car-a", 0, (3.0, 4.0, 0.0), category=hostile_class),),
    )
    root = write_root(tmp_path / "a", bad, folders=("plain-folder",))
    (root / "plain-folder" / "COMPLETE.json").write_text(
        json.dumps({"adapter": "<b>bold</b>"}), encoding="utf-8"
    )
    first = json.loads(dump_stats(dataset_stats(root, label="</title><script>alert(2)</script>")))
    # A statistics file is something a person can be sent: its folder names are data too.
    first["unreadable"] = [{"folder": "<i>broken</i>", "error": "<u>Error</u>"}]
    second = stats(tmp_path / "b", known_scene(), label="plain")
    page = render_html(compare_stats([first, second]))
    lowered = scanned(page)
    for token in ("<script", "<img", "<b>", "<i>", "<u>", "</title><script"):
        assert token not in lowered, token
    assert page.count("</title>") == 1 + page.count("<rect ")
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page  # the scene id, as text
    assert "&quot;&gt;&lt;img src=x onerror=alert(1)&gt;" in page  # the class name
    assert "&lt;/title&gt;&lt;script&gt;alert(2)&lt;/script&gt;" in page  # the label
    assert "&lt;b&gt;bold&lt;/b&gt;" in page  # the adapter name
    assert "&lt;i&gt;broken&lt;/i&gt; (&lt;u&gt;Error&lt;/u&gt;)" in page  # the folder name
    # Nothing hostile reached an attribute either: every attribute value is quote-free.
    assert re.search(r'="[^"]*<', page) is None


def test_the_same_documents_give_the_same_bytes_and_no_path_user_or_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for variable in ("USER", "LOGNAME", "USERNAME"):
        monkeypatch.setenv(variable, "pinned-account")
    monkeypatch.setattr(socket, "gethostname", lambda: "pinned-host")
    base = tmp_path / "pinned-account" / "pinned-host"
    first = stats(base / "a", known_scene(), agreeing_scene(), label="a")
    second = stats(base / "b", known_scene(last_height=2.6), label="b")
    diff = compare_stats([first, second])
    text, page = dump_diff(diff), render_html(diff)
    assert text == dump_diff(compare_stats([first, second]))
    assert page == render_html(compare_stats([first, second]))
    for output in (text, page):
        for leak in ("pinned-account", "pinned-host", str(tmp_path), tmp_path.name):
            assert leak not in output
    assert re.search(r"/[\w.-]+/[\w.-]+", text) is None
    # The order of the documents is the only thing that changes the reference.
    assert dump_diff(compare_stats([second, first])) != text


# --- the command, and both together ------------------------------------------------------


def test_diff_reads_folders_and_files_and_writes_both_outputs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    first = write_root(tmp_path / "a", known_scene())
    second = write_root(tmp_path / "b", known_scene(last_height=2.6))
    elsewhere = tmp_path / "out" / "b.json"
    main(["dataset", "stats", str(first), "--label", "a"])
    main(["dataset", "stats", str(second), "--label", "b", "--out", str(elsewhere)])
    capsys.readouterr()
    page, document = tmp_path / "report.html", tmp_path / "diff.json"
    outputs = ["--html", str(page), "--json", str(document)]
    main(["dataset", "diff", str(first), str(elsewhere), *outputs])
    out = capsys.readouterr()
    assert out.err == ""
    assert out.out == f"wrote {document}\nwrote {page}\ndatasets 2 differing parts 1\n"
    diff = json.loads(document.read_text(encoding="utf-8"))
    assert diff["differing"] == ["box_height_m[car]"]
    assert page.read_text(encoding="utf-8") == render_html(diff)
    assert document.read_text(encoding="utf-8") == dump_diff(diff)


def test_the_demo_scene_goes_through_both_commands(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    scenes = create(tmp_path / "demo", seed=0).scenes
    main(["dataset", "stats", str(scenes)])
    document = load_stats(scenes)
    assert [row["scene_id"] for row in document["scenes"]] == ["demo-junction"]
    page, copy = tmp_path / "report.html", tmp_path / "copy.json"
    copy.write_bytes((scenes / SIDECAR).read_bytes())
    main(["dataset", "diff", str(scenes), str(copy), "--html", str(page)])
    assert capsys.readouterr().out.endswith("datasets 2 differing parts 0\n")
    lowered = scanned(page.read_text(encoding="utf-8"))
    assert not [token for token in FORBIDDEN if token in lowered]


def test_diff_refuses_bad_input_with_what_to_do(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = write_root(tmp_path / "a", known_scene())
    good = tmp_path / "good.json"
    main(["dataset", "stats", str(root), "--out", str(good)])
    capsys.readouterr()
    page = tmp_path / "report.html"

    def refused(*arguments: str) -> tuple[int | str | None, str]:
        with pytest.raises(SystemExit) as raised:
            main(["dataset", "diff", *arguments])
        return raised.value.code, capsys.readouterr().err

    code, err = refused(str(good), str(good))
    assert code == 2
    assert err == (
        "coperceive dataset diff: nothing to write. Pass --html FILE, --json FILE or both.\n"
    )
    code, err = refused(str(good), "--html", str(page))
    assert code == 1 and "needs at least two statistics documents" in err
    code, err = refused(str(good), str(tmp_path / "missing.json"), "--html", str(page))
    assert code == 1 and "Cannot read" in err and "Pass a file written by" in err
    # A folder of scenes that `dataset stats` has not been run on (it was written with --out).
    code, err = refused(str(good), str(root), "--html", str(page))
    assert code == 1 and f"Cannot read {root / SIDECAR}" in err
    notes = tmp_path / "notes.json"
    notes.write_text("not json", encoding="utf-8")
    code, err = refused(str(good), str(notes), "--html", str(page))
    assert code == 1 and "is not a JSON text file" in err
    notes.write_text('{"format": "coperceive-failures"}', encoding="utf-8")
    code, err = refused(str(good), str(notes), "--html", str(page))
    assert code == 1 and f"{notes} is not a dataset statistics document" in err
    notes.write_text("[" * 200_000, encoding="utf-8")
    code, err = refused(str(good), str(notes), "--html", str(page))
    assert code == 1 and f"{notes} is nested too deeply to be a statistics document" in err
    assert "Pass a file written by `coperceive dataset stats`" in err
    assert not page.exists()


def test_help_says_what_diff_reads_and_writes(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as raised:
        build_parser("dataset").parse_args(["dataset", "diff", "--help"])
    assert raised.value.code == 0
    text = " ".join(capsys.readouterr().out.split())
    for expected in (
        "nothing loaded from elsewhere",
        "the first is the reference",
        "--html FILE",
        "computed with other timing limits than the first, is refused",
        "Pass --html, --json or both.",
    ):
        assert expected in text, expected


def test_comparing_documents_loads_no_table_reader() -> None:
    probe = (
        "import sys, json\n"
        "import coperceive.dataset_stats.compare, coperceive.dataset_stats.report\n"
        "print(json.dumps(sorted({name.split('.')[0] for name in sys.modules})))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", probe], check=True, capture_output=True, text=True, timeout=120
    )
    loaded = set(json.loads(done.stdout.strip().splitlines()[-1]))
    assert not loaded & {"numpy", "pyarrow", "PIL", "yaml", "matplotlib"}
