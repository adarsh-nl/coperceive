# SPDX-License-Identifier: Apache-2.0
"""The files of ``coperceive eval budget --out``: the document, three tables and the plot.

Everything is written from the document of :mod:`coperceive.evaluation.budget`. Run ids, model
names and scene ids are data: they are escaped for the format they are written into.
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
import shutil
import tempfile
import textwrap
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import cast

from coperceive.budget_figure import BudgetPlot, BudgetPoint, one_line, shown_name
from coperceive.evaluation.budget import FEATURES, KIND_LABELS, undrawn
from coperceive.evaluation.config import threshold_key
from coperceive.evaluation.report import overlap_tag

STEM = "communication-budget"
_SIZES = ("mean", "median", "maximum")
_MARKDOWN = re.compile(r"([\\`*_\[\]|~$<>&#!])")
_LATEX = {
    "\\": "\\textbackslash{}",
    "~": "\\textasciitilde{}",
    "^": "\\textasciicircum{}",
    "<": "\\textless{}",
    ">": "\\textgreater{}",
    "|": "\\textbar{}",
    **{character: "\\" + character for character in "%&_#${}"},
}
_LIGATURE = re.compile(r"([-`'])(?=\1)")  # LaTeX sets two of these as one other character
_Json = dict[str, object]


def _obj(value: object) -> _Json:
    return cast(_Json, value)


def ordered_runs(document: Mapping[str, object]) -> list[_Json]:
    """The runs in table order: by mean bytes per frame, then id; without a size last. A run's
    number in the tables and the plot is its place in this list, from 1."""

    def key(run: _Json) -> tuple[bool, float, str]:
        sizes = run["bytes_per_frame"]
        mean = cast(float, _obj(sizes)["mean"]) if sizes is not None else 0.0
        return (sizes is None, mean, str(run["run_id"]))

    return sorted(cast(list[_Json], document["runs"]), key=key)


def document_text(document: Mapping[str, object]) -> str:
    return json.dumps(document, indent=2, allow_nan=False) + "\n"


def _map_keys(document: Mapping[str, object]) -> list[str]:
    thresholds = cast(Sequence[float], _obj(document["evaluation"])["thresholds"])
    return [threshold_key(value) for value in thresholds]


def ap_label(document: Mapping[str, object], key: str) -> str:
    protocol = _obj(_obj(document["evaluation"])["protocol"])
    return f"mAP@{key} {overlap_tag(protocol['criterion'])}"


def _csv_cell(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    text = one_line(str(value))
    # A spreadsheet reads such a cell as a formula; the quote keeps it text.
    return f"'{text}" if text.startswith(("=", "+", "-", "@")) else text


def csv_text(document: Mapping[str, object]) -> str:
    """One row per run with unrounded values. A value that is not known is an empty cell."""
    keys = _map_keys(document)
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    header = ["number", "run", "model", "payload", "payload_from", "bits"]
    header += [f"mAP@{key}" for key in keys]
    header += [f"bytes_per_frame_{name}" for name in _SIZES]
    header += ["total_bytes", "frames", "frames_without_sender", "not_measured", "faulted"]
    header += ["input_noise", "scored_output", "checkpoint_md5", "evaluation_preset", "protocol"]
    writer.writerow([*header, "same_config"])
    evaluation = _obj(document["evaluation"])
    scoring = [_obj(evaluation["protocol"])["label"], evaluation["same_config"]]
    for number, run in enumerate(ordered_runs(document), start=1):
        payload, accuracy = _obj(run["payload"]), _obj(run["map"])
        sizes = _obj(run["bytes_per_frame"] or {})
        cells: list[object] = [number, run["run_id"], run["model"], payload["kind"]]
        cells += [payload["from"], payload["bits"], *(accuracy[key] for key in keys)]
        cells += [sizes.get(name) for name in _SIZES]
        cells += [sizes.get("total"), document["frames"], sizes.get("frames_without_sender")]
        cells += [run["not_measured"], run["faulted"], run["input_noise"], run["scored_output"]]
        presets = cast(list[_Json | None], run["presets"])
        names = ["none" if item is None else str(item["id"]) for item in presets]
        cells += [run["checkpoint_md5"], ", ".join(names), *scoring]
        writer.writerow([_csv_cell(cell) for cell in cells])
    return buffer.getvalue()


def _inputs(run: _Json) -> str:
    """What was done to the inputs of the run, or nothing."""
    if run["faulted"]:
        return "with a fault spec"
    return f"with input noise {run['input_noise']}" if run["input_noise"] else ""


def table_cells(document: Mapping[str, object]) -> tuple[list[str], list[list[str]]]:
    """Header and rows of the Markdown and LaTeX tables and the app's, not escaped yet."""
    keys = _map_keys(document)
    header = ["", "Run", "Sent", "Bits", *(ap_label(document, key) for key in keys)]
    header += ["Mean bytes per frame", "Median", "Maximum", "Frames without a sender", "Remark"]
    rows: list[list[str]] = []
    for number, run in enumerate(ordered_runs(document), start=1):
        payload, accuracy = _obj(run["payload"]), _obj(run["map"])
        sizes = _obj(run["bytes_per_frame"] or {})
        remarks = [_inputs(run)]
        if run["not_measured"] is not None:
            remarks.append(f"not measured: {run['not_measured']}")
        row = [str(number), str(run["run_id"]), KIND_LABELS[str(payload["kind"])]]
        row.append(str(payload["bits"] or ""))
        for key in keys:
            value = accuracy[key]
            row.append("n/a" if value is None else f"{cast(float, value):.3f}")
        row += [f"{cast(float, sizes[name]):,.1f}" if sizes else "" for name in _SIZES]
        row.append(str(sizes["frames_without_sender"]) if sizes else "")
        rows.append([*row, "; ".join(filter(None, remarks))])
    return header, rows


def _markdown(text: str) -> str:
    return _MARKDOWN.sub(r"\\\1", one_line(text))


def markdown_text(document: Mapping[str, object]) -> str:
    header, rows = table_cells(document)
    numeric = range(3, len(header) - 1)
    rule = ["---:" if index in numeric else "---" for index in range(len(header))]
    lines = [f"| {' | '.join(map(_markdown, header))} |", f"| {' | '.join(rule)} |"]
    lines += [f"| {' | '.join(map(_markdown, row))} |" for row in rows]
    lines += ["", _markdown(str(document["caption"]))]
    notes = list(cast(list[str], document["notes"]))
    notes += [str(item["message"]) for item in cast(list[_Json], document["warnings"])]
    for note in notes:
        lines += ["", f"- {_markdown(note)}"]
    return "\n".join(lines) + "\n"


def latex_escape(text: str) -> str:
    clean = one_line(text).replace("\N{REPLACEMENT CHARACTER}", "?")  # not in LaTeX's fonts
    escaped = "".join(_LATEX.get(character, character) for character in clean)
    return _LIGATURE.sub(r"\1{}", escaped)


def _latex_header(text: str) -> str:
    lines = textwrap.wrap(text, 10)
    stacked = "\\\\".join(map(latex_escape, lines))
    return f"\\shortstack[r]{{{stacked}}}" if len(lines) > 1 else latex_escape(text)


def latex_text(document: Mapping[str, object]) -> str:
    """A booktabs table with the remarks under it, each once with the numbers of its runs: a
    column for them would make every number too small to read. Every cell is in braces, so one
    that starts with ``[`` is not read as an argument of the line break before it."""
    header, rows = table_cells(document)
    spec = "rll" + "r" * (len(header) - 4)
    remarks: dict[str, list[str]] = {}
    for row in rows:
        if row[-1]:
            remarks.setdefault(row[-1], []).append(row[0])
    lines = [
        "% coperceive communication budget. Load booktabs and graphicx.",
        "\\begin{table}\n\\centering",
        "\\caption{" + latex_escape(str(document["caption"])) + "}",
        "\\resizebox{\\textwidth}{!}{%",
        "\\begin{tabular}{" + spec + "}\n\\toprule",
    ]
    body = [[_latex_header(cell) for cell in header], *([*map(latex_escape, row)] for row in rows)]
    ruled = [" & ".join(f"{{{cell}}}" for cell in row[:-1]) + " \\\\" for row in body]
    lines += [ruled[0], "\\midrule", *ruled[1:], "\\bottomrule", "\\end{tabular}}"]
    if remarks:
        lines += ["\\par\\smallskip", "{\\raggedright\\footnotesize"]
        for remark, numbers in remarks.items():
            runs = f"Run {numbers[0]}" if len(numbers) == 1 else f"Runs {', '.join(numbers)}"
            lines.append(f"{latex_escape(f'{runs}: {remark}')}\\par")
        lines += ["}"]
    return "\n".join([*lines, "\\end{table}", ""])


def budget_plot(document: Mapping[str, object]) -> BudgetPlot | None:
    """What the plot shows; ``None`` when no run has both a size and an accuracy."""
    key = threshold_key(cast(float, _obj(document["evaluation"])["plot_threshold"]))
    left_out = undrawn(document)
    points: list[BudgetPoint] = []
    for number, run in enumerate(ordered_runs(document), start=1):
        run_id, payload = str(run["run_id"]), _obj(run["payload"])
        if run_id in left_out:
            continue
        bits = cast(int | None, payload["bits"])
        about = KIND_LABELS[str(payload["kind"])]
        about += f", {bits} bit" if payload["kind"] == FEATURES else ""
        about += f", {shown_name(inputs)}" if (inputs := _inputs(run)) else ""
        points.append(
            BudgetPoint(
                run_id=run_id,
                number=number,
                payload=str(payload["kind"]),
                bits=bits,
                bytes_per_frame=cast(float, _obj(run["bytes_per_frame"])["mean"]),
                accuracy=cast(float, _obj(run["map"])[key]),
                checkpoint=str(run["checkpoint_md5"] or f"run {run_id}"),
                faulted=bool(run["faulted"]),
                key=f"{shown_name(run_id)} ({about})",
            )
        )
    if not points:
        return None
    note = "Different checkpoints are different training runs; their points are not joined."
    lines = tuple(tuple(line) for line in cast(list[list[str]], document["lines"]))
    if lines:
        note += " A line joins runs of one checkpoint whose recorded settings differ in the bit"
        note += " width alone."
    if not _obj(document["evaluation"])["same_config"]:
        note += " The runs were not all scored with the same config."
    if document["warnings"]:
        note += " The runs were not all scored under one evaluation preset."
    if left_out:
        note += f" Without a point (see the table): {len(left_out)}."
    return BudgetPlot(tuple(points), lines, ap_label(document, key), note)


RENDERERS = {".json": document_text, ".csv": csv_text, ".md": markdown_text, ".tex": latex_text}


def write_report(document: Mapping[str, object], out: Path) -> tuple[list[Path], str | None]:
    """Write the files into ``out``: the paths, and why there is no plot if there is none.

    Every file is made in a folder beside its place first, so a failure leaves the files of an
    earlier report as they were. Plot files of an earlier report do not outlive its table.
    """
    out.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=f".{STEM}-", dir=out))
    try:
        for suffix, render in RENDERERS.items():
            (work / f"{STEM}{suffix}").write_bytes(render(document).encode("utf-8"))
        why = _write_plot(document, work / STEM)
        written: list[Path] = []
        for suffix in (*RENDERERS, ".pdf", ".svg", ".png"):
            made, target = work / f"{STEM}{suffix}", out / f"{STEM}{suffix}"
            if made.exists():
                os.replace(made, target)
                written.append(target)
            else:
                target.unlink(missing_ok=True)
        return written, why
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _write_plot(document: Mapping[str, object], stem: Path) -> str | None:
    plot = budget_plot(document)
    if plot is None:
        return "no plot was written: no run has both a measured size and an accuracy"
    try:
        import matplotlib  # noqa: F401  # pyright: ignore[reportUnusedImport]
    except ImportError:
        return (
            "no plot was written: matplotlib is not installed. Install coperceive with its plot "
            "extra (coperceive[plot]) and run the command again"
        )
    from coperceive.paper_plots import write_accuracy_bytes

    write_accuracy_bytes(plot, stem)
    return None
