# SPDX-License-Identifier: Apache-2.0
"""One self-contained HTML page for a dataset comparison.

The page is a pure function of the comparison document: the same comparison
gives the same bytes. It has inline CSS and inline SVG only: no script, no
address of another file, no font or image from elsewhere, so it can be opened
from disk, mailed, or shown in a sandboxed frame. Every string that comes from
the data (labels, scene ids, class names, folder names) is escaped: that is the
control. Behind it, the page carries a Content-Security-Policy that allows its
own inline style and nothing else, so a browser that applies it loads and runs
nothing even from markup that got past the escaping. Each dataset has its own
labelled row in every chart and every number is also in a table, so nothing
depends on colour; every column or row of numbers names its dataset and its unit.
Light and dark follow the reader's system setting.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from html import escape
from typing import Any

from coperceive.plot_style import PALETTE

_STATUS = {
    "measured": "measured",
    "not_recorded": "not recorded",
    "not_applicable": "not applicable",
}
_TITLES = {
    "adapters": "Adapters",
    "agent_types": "Agent types",
    "classes": "Classes",
    "visibility": "Visibility",
    "track_id": "Track ids",
}
#: What the counts of each count table count.
_COUNTED = {"adapters": "scenes", "agent_types": "agents", "classes": "boxes"}
_TIMING = {
    "gap_factor": "Gap factor, times the agent's most common interval",
    "sync_tolerance_us": "Same-time tolerance, microseconds",
    "nearest_tolerance_us": "Nearest-pose limit, microseconds",
    "agents_timed": "Agents timed",
    "intervals": "Pose intervals",
    "gaps": "Gaps",
    "missing_frames": "Missing frames",
    "cross_agent_queries": "Cross-agent queries",
    "cross_agent_misses": "Cross-agent misses",
}
#: Nothing may be loaded, no script may run, no form may be sent and no base address set;
#: only the page's own inline style applies.
CSP = (
    '<meta http-equiv="Content-Security-Policy" '
    "content=\"default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; "
    "form-action 'none'\">"
)
_ONE_SIDED = "no values in one dataset"
_CSS = f"""
:root {{ color-scheme: light dark; --bg: #ffffff; --fg: #1b1f24; --muted: #57606a;
  --line: #d0d7de; --band: #f3f5f7; --bar: {PALETTE[5]}; }}
@media (prefers-color-scheme: dark) {{
  :root {{ --bg: #14171c; --fg: #e6e9ee; --muted: #9aa4b2; --line: #39414d;
    --band: #1c2027; --bar: {PALETTE[2]}; }} }}
body {{ margin: 0 auto; max-width: 62rem; padding: 1.5rem; background: var(--bg);
  color: var(--fg); font: 15px/1.5 system-ui, sans-serif; }}
h1 {{ font-size: 1.6rem; }}
h2 {{ font-size: 1.25rem; margin-top: 2.2rem; padding-top: 1rem;
  border-top: 1px solid var(--line); }}
h3 {{ font-size: 1.05rem; margin-top: 1.8rem; }}
.note {{ border-left: 4px solid var(--bar); background: var(--band); padding: 0.6rem 0.9rem; }}
.muted {{ color: var(--muted); }}
.wide {{ overflow-x: auto; }}
table {{ border-collapse: collapse; margin: 0.5rem 0; font-variant-numeric: tabular-nums; }}
th, td {{ border-bottom: 1px solid var(--line); padding: 0.25rem 0.6rem; text-align: right;
  vertical-align: top; }}
th:first-child, td:first-child {{ text-align: left; }}
svg {{ display: block; max-width: 100%; height: auto; }}
svg text {{ fill: var(--fg); font: 10px system-ui, sans-serif; }}
svg .quiet {{ fill: var(--muted); }}
svg .axis {{ stroke: var(--line); }}
svg .bar {{ fill: var(--bar); }}
summary {{ cursor: pointer; }}
a {{ color: inherit; }}
"""


def _num(value: float | int | None) -> str:
    if value is None:
        return "–"
    if isinstance(value, int):
        return f"{value:,}"
    if value == 0.0:
        return "0"
    size = abs(value)
    return f"{value:,.0f}" if size >= 100 else f"{value:.2f}" if size >= 1 else f"{value:.3g}"


def _pct(share: float | None) -> str:
    return "–" if share is None else f"{100 * share:.1f} %"


def _points(difference: float | None) -> str:
    return "–" if difference is None else f"{100 * difference:+.1f}"


def _clip(text: str, room: int) -> str:
    return text if len(text) <= room else text[: max(1, room - 1)] + "…"


def _table(head: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
    """A table of cells that are already escaped."""
    parts = ['<div class="wide"><table><thead><tr>']
    parts += [f'<th scope="col">{cell}</th>' for cell in head]
    parts.append("</tr></thead><tbody>")
    for row in rows:
        cells = "".join(f"<td>{cell}</td>" for cell in row[1:])
        parts.append(f'<tr><th scope="row">{row[0]}</th>{cells}</tr>')
    parts.append("</tbody></table></div>")
    return "".join(parts)


def _chart(
    title: str,
    bins: Sequence[str],
    ticks: Sequence[str] | None,
    names: Sequence[str],
    datasets: Sequence[Mapping[str, Any]],
    counted: str,
    unit: str | None = None,
) -> str:
    """One row of bars per dataset over the same bins; bar height is the share in the bin.

    ``ticks`` are the bin boundaries of a continuous measure, written where the bins
    meet; without them each bar has its own label under it. ``counted`` names what a
    count counts, ``unit`` the unit of the bins.
    """
    left, width, row, bar = 170, 720, 58, 44
    columns = len(bins)
    step = (width - left - 10) / columns
    peak = max(
        (share for entry in datasets for share in entry["shares"] or ()),
        default=0.0,
    )
    height = 8 + row * len(names) + 18
    parts = [
        f'<svg viewBox="0 0 {width} {height}" width="{width}" height="{height}" role="img" '
        f'aria-label="{escape(title)}: one row of bars per dataset. The numbers are in the '
        'tables below.">'
    ]
    for index, (name, entry) in enumerate(zip(names, datasets, strict=True)):
        base = 8 + row * index + bar
        parts.append(f'<text x="0" y="{base - 4}">{escape(_clip(name, 26))}</text>')
        parts.append(f'<line class="axis" x1="{left}" y1="{base}" x2="{width - 10}" y2="{base}"/>')
        if entry["shares"] is None:
            status = _STATUS.get(entry.get("status", ""), "nothing to count")
            parts.append(f'<text class="quiet" x="{left + 4}" y="{base - 4}">{status}</text>')
            continue
        for column, share in enumerate(entry["shares"]):
            if share <= 0:
                continue
            tall = max(1.0, bar * share / peak)
            where = bins[column] if unit is None else f"{bins[column]} {unit}"
            count = _num(entry["counts"][column])
            tip = f"{name}, {where}: {counted} {count} ({_pct(share)})"
            parts.append(
                f'<rect class="bar" x="{left + column * step + 1:.1f}" y="{base - tall:.1f}" '
                f'width="{step - 2:.1f}" height="{tall:.1f}"><title>{escape(tip)}</title></rect>'
            )
    axis = height - 6
    if unit is not None:
        parts.append(f'<text class="quiet" x="0" y="{axis}">{escape(f"Bin ({unit})")}</text>')
    room = max(1, int(step / 5.5))
    if ticks is None:
        for column, label in enumerate(bins):
            middle = left + (column + 0.5) * step
            parts.append(
                f'<text class="quiet" x="{middle:.1f}" y="{axis}" text-anchor="middle">'
                f"{escape(_clip(label, room))}</text>"
            )
    else:
        for column, label in enumerate(ticks, start=columns - len(ticks)):
            parts.append(
                f'<text class="quiet" x="{left + column * step:.1f}" y="{axis}" '
                f'text-anchor="middle">{escape(label)}</text>'
            )
    parts.append("</svg>")
    if peak > 0:
        parts.append(
            '<p class="muted">Bar height is the share of that dataset\'s values in the bin. '
            f"The tallest bar here is {_pct(peak)}.</p>"
        )
    return "".join(parts)


def _bin_table(
    first: str,
    bins: Sequence[str],
    names: Sequence[str],
    datasets: Sequence[Mapping[str, Any]],
    counted: str,
) -> str:
    """Every bin: per dataset its count, its share and (after the first) the share minus
    the first dataset's, each column headed with the dataset's name."""
    head = [first]
    for index, name in enumerate(names):
        head += [f"{escape(name)}: {counted}", f"{escape(name)}: share"]
        if index:
            head.append(f"{escape(name)}: share minus first, percentage points")
    rows: list[list[str]] = []
    for column, label in enumerate(bins):
        cells = [escape(label)]
        for index, entry in enumerate(datasets):
            measured = entry["shares"] is not None
            cells.append(_num(entry["counts"][column]) if entry["counts"] is not None else "–")
            cells.append(_pct(entry["shares"][column]) if measured else "–")
            if index:
                differences = entry["share_differences"]
                cells.append(_points(differences[column] if differences is not None else None))
        rows.append(cells)
    return _table(head, rows)


def _name(item: Mapping[str, Any]) -> str:
    """The heading of a count table or of a measure (with its class)."""
    if "class" not in item:
        return _TITLES[item["name"]]
    return item["title"] + (f" [{item['class']}]" if item["class"] is not None else "")


def _ranking(
    items: Sequence[Mapping[str, Any]], anchors: Sequence[str], names: Sequence[str]
) -> str:
    """Tables and distributions, most different first: by distance, then the ones only
    one of two datasets has values for, then the ones without a difference. The adapters
    table is left out: two datasets differ there by what they are."""
    ranked: list[tuple[tuple[int, float, int], list[str]]] = []
    for index, item in enumerate(items):
        if item["name"] == "adapters":
            continue
        entries = item["datasets"]
        cells = [f'<a href="#{anchors[index]}">{escape(_name(item))}</a>']
        largest, one_sided = 0.0, False
        for entry in entries[1:]:
            if entry["distance"] is not None:
                largest = max(largest, entry["distance"])
                cells.append(_num(entry["distance"]))
            elif (entry["shares"] is None) != (entries[0]["shares"] is None):
                one_sided = True
                cells.append(_ONE_SIDED)
            else:
                cells.append("–")
        group = 0 if largest > 0 else 1 if one_sided else 2
        ranked.append(((group, -largest, index), cells))
    head = [
        "Table or distribution",
        *[f"{escape(name)}: distance from first, 0 to 1" for name in names[1:]],
    ]
    return _table(head, [cells for _key, cells in sorted(ranked, key=lambda row: row[0])])


def _status(entry: Mapping[str, Any]) -> str:
    words = _STATUS[entry["status"]]
    return escape(f"{words}: {entry['reason']}" if entry["reason"] else words)


def _measure_section(anchor: str, measure: Mapping[str, Any], names: Sequence[str]) -> str:
    entries = measure["datasets"]
    # No dataset has a value below the first edge: that bin is left out of chart and table.
    start = 0 if any(entry["counts"] and entry["counts"][0] for entry in entries) else 1
    bins = measure["bins"][start:]
    datasets: list[dict[str, Any]] = []
    for entry in entries:
        row = dict(entry)
        for key in ("counts", "shares", "share_differences"):
            row[key] = None if entry[key] is None else entry[key][start:]
        datasets.append(row)
    unit = escape(measure["unit"])
    ticks = None if measure["whole"] else [f"{edge:g}" for edge in measure["edges"]]
    parts = [
        f'<h3 id="{anchor}">{escape(_name(measure))} <span class="muted">'
        f"({escape(measure['name'])}, {unit})</span></h3>",
        f"<p>{escape(measure['definition'])}</p>",
        _chart(_name(measure), bins, ticks, names, datasets, "values", measure["unit"]),
    ]
    if ticks is not None:
        parts.append(
            f'<p class="muted">The last bar holds values of {ticks[-1]} {unit} and above.</p>'
        )
    rows: list[list[str]] = []
    for label, entry in zip(names, entries, strict=True):
        summary: dict[str, Any] = entry["summary"] or {}
        values = [summary.get(key) for key in ("min", "p05", "median", "p95", "max")]
        if measure["whole"]:  # counts: a whole number is written as one
            values = [int(v) if isinstance(v, float) and v.is_integer() else v for v in values]
        rows.append(
            [
                escape(label),
                _status(entry),
                _num(summary.get("count")),
                _num(entry["left_out"]),
                *[_num(value) for value in values],
                _num(entry["distance"]),
            ]
        )
    head = ["Dataset", "Status", "Values", "Left out"]
    head += [f"{key} ({unit})" for key in ("Min", "5 %", "Median", "95 %", "Max")]
    parts.append(_table([*head, "Distance from first, 0 to 1"], rows))
    parts.append(
        "<details><summary>Every bin</summary>"
        + _bin_table(f"Bin ({unit})", bins, names, datasets, "values")
        + "</details>"
    )
    return "".join(parts)


def render_html(diff: Mapping[str, Any]) -> str:
    """The comparison ``compare_stats`` returned, as one HTML document."""
    datasets = diff["datasets"]
    names = [entry["label"] for entry in datasets]
    compared = ", ".join(
        f"{_num(entry['totals']['scenes'])} for {escape(entry['label'])}" for entry in datasets
    )
    items = [*diff["tables"], *diff["measures"]]
    anchors = [f"s{index}" for index in range(len(items))]
    definitions = diff["definitions"]
    body = [
        "<h1>Dataset comparison</h1>",
        f'<p class="note">{escape(diff["note"])} Scenes compared: {compared}. The first '
        f"dataset, {escape(names[0])}, is the reference for every difference.</p>",
        "<h2>What was compared</h2>",
        _table(
            ["Dataset", "Scenes", "Samples", "Agents", "Boxes", "Folders that could not be read"],
            [
                [
                    escape(entry["label"]),
                    *[_num(entry["totals"][key]) for key in ("scenes", "samples", "agents")],
                    _num(entry["totals"]["boxes"]),
                    _num(len(entry["unreadable"])),
                ]
                for entry in datasets
            ],
        ),
        '<p class="muted">Each dataset is named by the label of its statistics document, in '
        "the order the documents were given; a label that two documents share is followed by "
        f"(2), (3) and so on. {escape(definitions['totals'])}</p>",
        "<h2>Where they differ most</h2>",
        "<p>Distance is half the sum of the absolute differences between a dataset's share "
        "per bin and the first dataset's: 0 means the same shape, 1 means no overlap. The "
        f"largest distance comes first. Then come the rows marked: {_ONE_SIDED}. There, "
        "that dataset or the first has nothing to measure and the other has. A dash means "
        "neither has values. The adapters table is not ranked.</p>",
        _ranking(items, anchors, names),
        "<h2>Counts</h2>",
    ]
    for anchor, table in zip(anchors, diff["tables"], strict=False):
        body.append(f'<h3 id="{anchor}">{_name(table)}</h3>')
        body.append(f"<p>{escape(definitions[table['name']])}</p>")
        kinds = [sum(1 for count in entry["counts"] if count) for entry in table["datasets"]]
        if table["name"] == "classes" and 1 in kinds:
            body.append(
                "<p>A dataset with a single class here may still hold several kinds of "
                "objects: some adapters write one class name for every box. This table shows "
                "what the prepared scenes say.</p>"
            )
        counted = _COUNTED[table["name"]]
        if table["bins"]:
            bins, entries = table["bins"], table["datasets"]
            body.append(_chart(_name(table), bins, None, names, entries, counted))
            body.append(_bin_table(_name(table), bins, names, entries, counted))
        else:
            body.append('<p class="muted">Nothing to count in any dataset.</p>')
    body.append("<h2>What the scenes record</h2>")
    for block in diff["coverage"]:
        body.append(f"<h3>{_TITLES[block['name']]}</h3><p>{escape(block['definition'])}</p>")
        rows = [
            [
                escape(label),
                _status(entry),
                _num(entry["with_value"]),
                _num(entry["boxes"]),
                _pct(entry["share"]),
            ]
            for label, entry in zip(names, block["datasets"], strict=True)
        ]
        head = ["Dataset", "Status", "Boxes with a value", "Boxes", "Share of boxes"]
        body.append(_table(head, rows))
    timing = diff["timing"]
    body.append(f"<h2>Timing</h2><p>{escape(timing['definition'])}</p>")
    body.append(
        _table(
            ["Count or limit", *[escape(name) for name in names]],
            [
                [
                    f'{words} <span class="muted">({key})</span>',
                    *[_num(entry[key]) for entry in timing["datasets"]],
                ]
                for key, words in _TIMING.items()
            ],
        )
    )
    body.append(
        "<h2>Distributions</h2><p>A bin a–b holds the values from a up to, but not "
        "including, b. For whole-number counts (agents, boxes) a bin names the values it "
        "holds, both ends included.</p>"
    )
    for anchor, measure in zip(anchors[len(diff["tables"]) :], diff["measures"], strict=True):
        body.append(_measure_section(anchor, measure, names))
    body.append("<h2>Scenes</h2>")
    for entry in datasets:
        unreadable = ", ".join(
            f"{escape(row['folder'])} ({escape(row['error'])})" for row in entry["unreadable"]
        )
        rows = [
            [escape(row["scene_id"]), *[_num(row[key]) for key in ("samples", "agents", "boxes")]]
            for row in entry["scenes"]
        ]
        body.append(
            f"<details><summary>{escape(entry['label'])}: {_num(len(rows))} scenes</summary>"
            + (
                f"<p>Folders that could not be read: {unreadable}. No number in this report "
                "includes them.</p>"
                if unreadable
                else ""
            )
            + _table(["Scene", "Samples", "Agents", "Boxes"], rows)
            + "</details>"
        )
    return (
        f'<!DOCTYPE html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n{CSP}\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>Dataset comparison</title>\n<style>{_CSS}</style>\n</head>\n<body>\n"
        + "\n".join(body)
        + "\n</body>\n</html>\n"
    )
