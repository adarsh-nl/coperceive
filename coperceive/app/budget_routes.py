# SPDX-License-Identifier: Apache-2.0
"""``POST /api/communication-budget``: ``coperceive eval budget`` for the runs in the app.

One answer holds what the page shows and what it saves, made once: the document of
:func:`coperceive.evaluation.budget.build_budget`, the cells of the command's table, the
command's plot, and the files of ``eval budget --out`` in one zip. The files are made in a
temporary folder of the server and nothing is written beside the scenes or the runs. No size
and no accuracy is worked out here, and a refusal is the module's own sentence.
"""

from __future__ import annotations

import base64
import io
import tempfile
import zipfile
from collections.abc import Callable, Iterable, Sequence
from functools import partial
from pathlib import Path
from typing import cast

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from coperceive.budget_figure import one_line
from coperceive.errors import CoperceiveError
from coperceive.evaluation.budget import build_budget, check_request
from coperceive.evaluation.budget_report import STEM, table_cells, write_report
from coperceive.evaluation.report import scored_scenes
from coperceive.viewdata import scene_directories

_ZIP_TIME = (1980, 1, 1, 0, 0, 0)  # the same runs give the same archive
_NAMED = 3


class BudgetRun(BaseModel):
    model_config = ConfigDict(extra="forbid")
    run_id: str
    payload: str | None = Field(
        default=None,
        description="What its agents sent, as --payload RUN=KIND: features, boxes, raw_points or "
        "none. Null where run.json says it.",
    )


class BudgetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    runs: list[BudgetRun] = Field(max_length=256)  # the report itself says how many it takes
    threshold: float | None = Field(default=None, description="As --threshold.")


class BudgetTable(BaseModel):
    header: list[str]
    rows: list[list[str]]


class BudgetView(BaseModel):
    document: dict[str, object] = Field(
        description="docs/spec/communication-budget.schema.json, version 1."
    )
    table: BudgetTable = Field(description="The cells of the command's table.")
    caption: str
    lines: list[list[str]] = Field(description="The runs that a line of the plot joins, in order.")
    remarks: list[str] = Field(
        description="The document's warnings, then left_out, then the document's notes."
    )
    left_out: list[str] = Field(
        description="A sentence per run that was also scored on scenes that are not open here."
    )
    figure_png: str | None = Field(description="The command's plot, base64; null without one.")
    no_figure: str | None = Field(description="Why there is no plot.")
    files: list[str] = Field(description="The names in the archive.")
    archive_name: str
    archive: str = Field(description="The files of eval budget --out in one zip, base64.")


def add_budget_routes(
    app: FastAPI,
    predictions_root: Callable[[FastAPI], Path],
    remote_call: Callable[[Callable[[], object]], object],
) -> None:
    """Add the route. ``remote_call`` turns the errors of a read over SSH into answers."""

    @app.post("/api/communication-budget", response_model=BudgetView)
    def communication_budget(body: BudgetRequest) -> dict[str, object]:
        """Accuracy against measured bytes per frame of two or more evaluated runs: the
        document, table, plot and files of ``coperceive eval budget`` with the same runs. In
        ``table``, ``caption``, ``lines``, ``remarks`` and ``left_out`` a character that does
        not print is replaced, as in the command's table; ``document`` has the names as they
        are. Writes nothing beside the scenes or the runs."""
        predictions = predictions_root(app)
        root: Path = app.state.root
        run_ids = [run.run_id for run in body.runs]
        payloads = {run.run_id: run.payload for run in body.runs if run.payload is not None}
        try:
            check_request(predictions, run_ids, payloads)  # before any scene is fetched
            scored = {run_id: scored_scenes(predictions, run_id) for run_id in run_ids}
            remote = app.state.remote
            if remote is not None:
                # A cluster scene is on this computer only once it has been opened. Without
                # this the report would cover the scenes that happen to have been looked at.
                for scene_id in sorted({name for names in scored.values() for name in names}):
                    remote_call(partial(remote.ensure, scene_id))
            here = {path.name for path in scene_directories(root)}
            document = build_budget(
                root, predictions, run_ids, payloads=payloads, threshold=body.threshold
            )
            left_out = _left_out(scored, here)
            return {"document": document, **_shown(document, left_out), **_files(document)}
        except CoperceiveError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except (OSError, ValueError) as exc:
            detail = f"the report could not be made: {exc}. Check that the scenes and runs are "
            detail += "still there and that the disk is not full, then ask again"
            raise HTTPException(status_code=400, detail=detail) from exc


def _printable(texts: Iterable[str]) -> list[str]:
    """As the command's table has them: a name cannot reorder or break the line it is in."""
    return [one_line(text) for text in texts]


def _shown(document: dict[str, object], left_out: list[str]) -> dict[str, object]:
    """What the page writes as text."""
    header, rows = table_cells(document)
    warnings = cast(list[dict[str, object]], document["warnings"])
    notes = cast(list[str], document["notes"])
    remarks = [*(str(item["message"]) for item in warnings), *left_out, *notes]
    return {
        "table": {"header": _printable(header), "rows": [_printable(row) for row in rows]},
        "caption": one_line(str(document["caption"])),
        "lines": [_printable(line) for line in cast(list[list[str]], document["lines"])],
        "remarks": _printable(remarks),
        "left_out": _printable(left_out),
    }


def _left_out(scored: dict[str, list[str]], here: set[str]) -> list[str]:
    """The command leaves these scenes out too, but its user named the scenes root."""
    found: list[str] = []
    for run_id, names in sorted(scored.items()):
        missing = [name for name in names if name not in here]
        if missing:
            one = len(missing) == 1
            scenes = "1 scene that is" if one else f"{len(missing)} scenes that are"
            found.append(
                f"Run {run_id} was also scored on {scenes} not among the scenes open here "
                f"({_some(missing)}). {'It is' if one else 'They are'} not in this report."
            )
    return found


def _some(names: Sequence[str]) -> str:
    more = f" and {len(names) - _NAMED} more" if len(names) > _NAMED else ""
    return ", ".join(names[:_NAMED]) + more


def _files(document: dict[str, object]) -> dict[str, object]:
    """The files that ``eval budget --out`` writes, zipped, and the plot among them."""
    with tempfile.TemporaryDirectory(prefix="coperceive-budget-") as folder:
        written, no_plot = write_report(document, Path(folder))
        contents = {path.name: path.read_bytes() for path in written}
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as archive:
        for name, data in contents.items():
            info = zipfile.ZipInfo(name, _ZIP_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, data)
    figure = contents.get(f"{STEM}.png")
    return {
        "figure_png": None if figure is None else base64.b64encode(figure).decode("ascii"),
        "no_figure": no_plot,
        "files": list(contents),
        "archive_name": f"{STEM}.zip",
        "archive": base64.b64encode(packed.getvalue()).decode("ascii"),
    }
