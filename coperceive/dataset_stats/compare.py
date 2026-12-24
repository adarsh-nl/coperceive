# SPDX-License-Identifier: Apache-2.0
"""Compare dataset statistics documents, table by table and bin by bin.

The result (format ``coperceive-dataset-diff`` version 1) holds, for every count
table and every measure, each dataset's counts, its share per bin, the share
minus the first dataset's share, and one distance per dataset: half the sum of
the absolute share differences from the first dataset, 0 for the same shape and
1 for no overlap. ``identical`` is true when every dataset has the same counts, and
for a measure also the same summary, status, reason and number left out; ``differing``
names every part that is not identical. Every document is checked first
(``check_stats``: its format version, schema, bin edges and sums), and documents
computed with other timing limits are refused. Nothing here reads a scene; the input
is the documents alone, so the same documents give the same bytes.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from coperceive.dataset_stats.spec import (
    DEFINITIONS,
    MEASURES,
    NOT_RECORDED,
    PER_CLASS,
    SIDECAR,
    DatasetStatsError,
    check_stats,
)

DIFF_FORMAT = "coperceive-dataset-diff"
DIFF_VERSION = 1
DIFF_NOTE = (
    "This compares the scenes each statistics document was computed from. They may be a "
    "small sample of each dataset, so a difference here is a difference between these "
    "scenes and not necessarily between the datasets."
)
_TABLES = ("adapters", "agent_types", "classes")
_NO_CLASS = "These scenes have no box of this class."
_LIMITS = ("gap_factor", "sync_tolerance_us", "nearest_tolerance_us")
#: Besides the counts, what a measure must have in common in every dataset to be identical.
_SAME = ("summary", "status", "reason", "left_out")


def stats_file(path: Path) -> Path:
    """The file a ``dataset diff`` argument names: the path, or a folder's default file."""
    return path / SIDECAR if path.is_dir() else path


def load_stats(path: Path) -> dict[str, Any]:
    """Read and check one statistics document: a file, or a folder of scenes that
    ``coperceive dataset stats`` has written its default file into."""
    file = stats_file(path)
    advice = (
        "Pass a file written by `coperceive dataset stats`, or a folder of scenes that "
        "command has been run on without --out."
    )
    try:
        loaded: object = json.loads(file.read_text(encoding="utf-8"))
    except OSError as exc:
        reason = exc.strerror or type(exc).__name__
        raise DatasetStatsError(f"Cannot read {file}: {reason}. {advice}") from None
    except ValueError:
        raise DatasetStatsError(f"{file} is not a JSON text file. {advice}") from None
    except RecursionError:
        raise DatasetStatsError(
            f"{file} is nested too deeply to be a statistics document. {advice}"
        ) from None
    return check_stats(loaded, source=str(file))


def bin_labels(edges: Sequence[float], whole: bool) -> list[str]:
    """One label per bin: below the first edge, each ``[low, high)``, the last edge and up."""
    labels = [f"< {edges[0]:g}"]
    for low, high in zip(edges, edges[1:], strict=False):
        if whole:
            labels.append(f"{low:g}" if high - low == 1 else f"{low:g}–{high - 1:g}")
        else:
            labels.append(f"{low:g}–{high:g}")
    return [*labels, f"≥ {edges[-1]:g}"]


def compare_stats(documents: Sequence[Mapping[str, Any]]) -> dict[str, object]:
    """The comparison of two or more statistics documents. The first is the reference."""
    if len(documents) < 2:
        raise DatasetStatsError(
            "A comparison needs at least two statistics documents. Run `coperceive dataset "
            "stats` on each folder of scenes, then pass the files it wrote."
        )
    docs = [
        check_stats(dict(document), source=f"Statistics document {number}")
        for number, document in enumerate(documents, start=1)
    ]
    labels: list[str] = []
    for doc in docs:
        label, number = doc["label"], 2
        while label in labels:  # two documents with one label stay apart
            label, number = f"{doc['label']} ({number})", number + 1
        labels.append(label)
    differing: list[str] = []
    if any(doc["totals"] != docs[0]["totals"] for doc in docs):
        differing.append("totals")
    tables: list[dict[str, object]] = []
    for name in _TABLES:
        keys = sorted({key for doc in docs for key in doc[name]})
        vectors = [[doc[name].get(key, 0) for key in keys] for doc in docs]
        same = all(vector == vectors[0] for vector in vectors)
        tables.append({"name": name, "bins": keys, "identical": same, "datasets": _bins(vectors)})
        if not same:
            differing.append(name)
    coverage: list[dict[str, object]] = []
    for name in ("visibility", "track_id"):
        rows = [dict(doc["coverage"][name]) for doc in docs]
        definition = [row.pop("definition") for row in rows][0]
        same = all(row == rows[0] for row in rows)
        coverage.append(
            {"name": name, "definition": definition, "identical": same, "datasets": rows}
        )
        if not same:
            differing.append(f"coverage.{name}")
    timing = [dict(doc["timing"]) for doc in docs]
    timing_definition = [row.pop("definition") for row in timing][0]
    for number, row in enumerate(timing[1:], start=2):
        other = [
            f"{key} {timing[0][key]} and {row[key]}"
            for key in _LIMITS
            if row[key] != timing[0][key]
        ]
        if other:
            raise DatasetStatsError(
                f"Statistics document {number} ({labels[number - 1]}) was computed with other "
                f"timing limits than document 1 ({labels[0]}): {', '.join(other)}, so their "
                "timing would not compare like with like. Run `coperceive dataset stats` "
                "again on both folders of scenes with the same version of coperceive, then "
                "compare the new files."
            )
    if any(row != timing[0] for row in timing):
        differing.append("timing")
    measures: list[dict[str, object]] = []
    classes = sorted({key for doc in docs for key in doc["classes"]})
    found = [{(row["name"], row["class"]): row for row in doc["measures"]} for doc in docs]
    for measure in MEASURES:
        for category in classes if measure.name in PER_CLASS else [None]:
            rows = [by_key.get((measure.name, category)) for by_key in found]
            vectors = [_vector(row) for row in rows]
            entries = _bins(vectors)
            for entry, row in zip(entries, rows, strict=True):
                entry["status"] = NOT_RECORDED if row is None else row["status"]
                entry["reason"] = _NO_CLASS if row is None else row["reason"]
                entry["left_out"] = 0 if row is None else row["left_out"]
                entry["summary"] = None if row is None else row["summary"]
            same = all(
                vector == vectors[0] and all(entry[key] == entries[0][key] for key in _SAME)
                for vector, entry in zip(vectors, entries, strict=True)
            )
            measures.append(
                {
                    "name": measure.name,
                    "title": measure.title,
                    "class": category,
                    "unit": measure.unit,
                    "whole": measure.whole,
                    "definition": measure.definition,
                    "edges": list(measure.edges),
                    "bins": bin_labels(measure.edges, measure.whole),
                    "identical": same,
                    "datasets": entries,
                }
            )
            if not same:
                suffix = "" if category is None else f"[{category}]"
                differing.append(measure.name + suffix)
    return {
        "format": DIFF_FORMAT,
        "format_version": DIFF_VERSION,
        "note": DIFF_NOTE,
        "datasets": [
            {
                "label": label,
                "totals": doc["totals"],
                "scenes": doc["scenes"],
                "unreadable": doc["unreadable"],
            }
            for label, doc in zip(labels, docs, strict=True)
        ],
        "differing": differing,
        "definitions": DEFINITIONS,
        "tables": tables,
        "coverage": coverage,
        "timing": {"definition": timing_definition, "datasets": timing},
        "measures": measures,
    }


def dump_diff(diff: Mapping[str, object]) -> str:
    """The comparison as text. The same comparison always gives the same text."""
    return json.dumps(diff, indent=2, ensure_ascii=False) + "\n"


def _vector(row: Mapping[str, Any] | None) -> list[int] | None:
    """Below, every bin, above: the counts of one measure, or None without values."""
    if row is None or row["histogram"] is None:
        return None
    histogram = row["histogram"]
    return [histogram["below"], *histogram["counts"], histogram["above"]]


def _bins(vectors: Sequence[list[int] | None]) -> list[dict[str, Any]]:
    """Per dataset: counts, shares, shares minus the first dataset's, and the distance."""
    entries: list[dict[str, Any]] = []
    first: list[float] | None = None
    for index, vector in enumerate(vectors):
        total = sum(vector) if vector is not None else 0
        shares = [count / total for count in vector] if vector is not None and total else None
        if index == 0:
            first = shares
        differences = (
            [share - base for share, base in zip(shares, first, strict=True)]
            if shares is not None and first is not None
            else None
        )
        entries.append(
            {
                "counts": vector,
                "shares": shares,
                "share_differences": differences,
                "distance": (
                    sum(abs(value) for value in differences) / 2
                    if differences is not None
                    else None
                ),
            }
        )
    return entries
