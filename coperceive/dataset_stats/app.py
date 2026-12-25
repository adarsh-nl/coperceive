# SPDX-License-Identifier: Apache-2.0
"""The dataset report of the app: which statistics documents a folder has, and their report.

The Library asks two things: the statistics documents its folder holds (``list``), and the
report of the ones the user chose (``report``). :func:`answer` answers both with one JSON
document. The local server returns it from ``GET /api/dataset-stats`` and
``POST /api/dataset-stats/report``, and ``coperceive dataset app`` prints it for the desktop
app, which runs that command on the library folder. A page served by ``coperceive serve``
and the desktop app therefore show the same thing.

A document is looked for in the folder itself and in each folder directly in it (the
Library keeps one folder per dataset), at ``.coperceive-index/dataset-stats.json``, where
``coperceive dataset stats`` writes it. A report names its documents by those folder names.
A name is only compared with the folders listed, never joined into a path. The report is
the page ``coperceive dataset diff --html`` writes for the same documents in the same
order. Nothing here writes anything or reads a scene.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

from coperceive.dataset_stats.compare import compare_stats
from coperceive.dataset_stats.report import render_html
from coperceive.dataset_stats.spec import SIDECAR, DatasetStatsError, check_stats

REQUESTS = ("list", "report")
#: The folder name of the document of the folder itself.
HERE = "."
_AGAIN = "Write it again with `coperceive dataset stats` on that folder."


def _where(folder: str) -> str:
    return "this folder" if folder == HERE else f"the folder {folder}"


def _read(file: Path, folder: str) -> dict[str, Any]:
    """The checked document in ``file``; every failure is a sentence that says what to do."""
    source = f"The statistics document of {_where(folder)}"
    try:
        loaded: object = json.loads(file.read_text(encoding="utf-8"))
    except OSError as exc:
        reason = exc.strerror or type(exc).__name__
        raise DatasetStatsError(
            f"{source} cannot be read ({reason}). Check that you may read it. {_AGAIN}"
        ) from None
    except (ValueError, RecursionError):
        raise DatasetStatsError(
            f"{source} is not a statistics document in JSON. {_AGAIN}"
        ) from None
    return check_stats(loaded, source=source)


def documents(root: Path) -> list[tuple[str, dict[str, Any] | None, str | None]]:
    """Every statistics document of ``root``: folder name, document or None, problem or None.

    The folder itself comes first, then each folder directly in it in name order; names
    the scene lists skip (a leading dot, ``.partial``) are skipped here too.
    """
    try:
        children = sorted(
            child.name
            for child in root.iterdir()
            if not child.name.startswith(".")
            and not child.name.endswith(".partial")
            and child.is_dir()
        )
    except OSError as exc:
        reason = exc.strerror or type(exc).__name__
        raise DatasetStatsError(
            f"The folder {root} cannot be read ({reason}). Check that it exists and that you "
            "may read it, or choose another folder."
        ) from None
    found: list[tuple[str, dict[str, Any] | None, str | None]] = []
    for folder in (HERE, *children):
        file = root / SIDECAR if folder == HERE else root / folder / SIDECAR
        try:
            present = file.is_file()
        except OSError as exc:  # for example a folder this user may not open
            reason = exc.strerror or type(exc).__name__
            problem = (
                f"The statistics document of {_where(folder)} cannot be looked for ({reason}). "
                "Check that you may open that folder, then look again."
            )
            found.append((folder, None, problem))
            continue
        if not present:
            continue
        try:
            found.append((folder, _read(file, folder), None))
        except DatasetStatsError as exc:
            found.append((folder, None, str(exc)))
    return found


def list_answer(root: Path) -> dict[str, object]:
    """What the list shows: per document its folder, label and totals, or its problem."""
    rows: list[dict[str, object]] = []
    for folder, document, problem in documents(root):
        rows.append(
            {
                "folder": folder,
                "label": None if document is None else document["label"],
                "totals": None if document is None else document["totals"],
                "unreadable": None if document is None else len(document["unreadable"]),
                "problem": problem,
            }
        )
    return {"documents": rows}


def report_answer(root: Path, folders: Sequence[str]) -> dict[str, object]:
    """The report of the documents of ``folders``, in that order (the first is the reference),
    or ``error``: a sentence that says why there is no report and what to do."""
    answer: dict[str, object] = {
        "folders": list(folders),
        "labels": [],
        "differing": [],
        "html": None,
        "error": None,
    }
    found = {folder: (document, problem) for folder, document, problem in documents(root)}
    chosen: list[dict[str, Any]] = []
    for folder in folders:
        document, problem = found.get(folder, (None, None))
        if folders.count(folder) > 1:
            problem = f"The statistics of {_where(folder)} are chosen twice. Choose each once."
        elif folder not in found:
            problem = (
                f"There is no statistics document in {_where(folder)}. Look at the list again; "
                "it may have changed since it was shown."
            )
        if problem is not None or document is None:
            answer["error"] = problem
            return answer
        chosen.append(document)
    if len(chosen) < 2:
        answer["error"] = "Choose at least two statistics documents to compare."
        return answer
    try:
        diff = compare_stats(chosen)
    except DatasetStatsError as exc:
        answer["error"] = str(exc)
        return answer
    answer["labels"] = [entry["label"] for entry in cast(list[dict[str, str]], diff["datasets"])]
    answer["differing"] = diff["differing"]
    answer["html"] = render_html(diff)
    return answer


def answer(root: Path, request: str, folders: Sequence[str] = ()) -> dict[str, object]:
    """One answer of the Library's dataset report for ``root``."""
    if request == "list":
        return list_answer(root)
    if request == "report":
        return report_answer(root, folders)
    raise DatasetStatsError(f"The dataset report has no request named {request!r}.")
