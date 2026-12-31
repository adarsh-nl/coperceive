# SPDX-License-Identifier: Apache-2.0
"""``coperceive experiment grid-scores``: the scores of a grid's finished cells in one file.

Every task of a grid scores its own run (``model run --evaluate``). This command reads each
cell's results, pools its scenes with the functions of ``coperceive eval report``, prints one
line per cell and writes ``<out>/<run-id>.scores.json``. It runs no model and submits no job.

A cell counts only when its run is whole: its ``evaluation.json`` says that every selected
scene was scored, and the results of exactly those scenes are in the run folder (a task may
still be copying them there). Any other cell is named with the reason and has no number.
Scores made under different evaluation configs are refused, because one table holds one.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import cast

from coperceive.errors import CoperceiveError
from coperceive.evaluation.config import DEFAULT_CONFIG, config_json
from coperceive.evaluation.report import (
    aggregate,
    ap_column,
    collect_scored,
    recorded_presets,
    scored_scenes,
)
from coperceive.evaluation.scoring import read_record
from coperceive.models.experiment_commands import ExperimentError
from coperceive.models.experiment_grid import GridRecordCell, read_grid_cells
from coperceive.models.slurm import validate_run_id, write_text_atomic

SCORES_FORMAT = "coperceive-experiment-grid-scores"
SCORES_VERSION = 1
MAX_REASON = 400


@dataclass(frozen=True)
class CellScores:
    """One cell's pooled numbers (``mAP@<t> all`` to its value, ``None`` where no class has
    ground truth) and what they were scored under; or ``reason``, why it has none."""

    cell: GridRecordCell
    reason: str | None = None
    maps: Mapping[str, float | None] = field(default_factory=dict[str, "float | None"])
    config: Mapping[str, object] = field(default_factory=dict[str, object])
    config_file: str | None = None
    preset: tuple[str, str] | None = None

    @property
    def rules(self) -> tuple[object, ...]:
        """What must be the same in every cell of one table."""
        return (dict(self.config), self.preset)


def scores_path(out: Path, run_id: str) -> Path:
    return out / f"{validate_run_id(run_id)}.scores.json"


def score_of(out: Path, cell: GridRecordCell) -> CellScores:
    """The scores of one cell as its own run folder holds them."""
    if not (out / cell.run_id).is_dir():
        return CellScores(cell, "it has no run yet")
    try:
        found = _read(out, cell)
    except (CoperceiveError, OSError, ValueError, KeyError, TypeError) as error:
        found = CellScores(cell, f"its results cannot be read: {error}")
    if found.reason is None:
        return found
    # It may quote a file. One short line of printable text, or the app refuses all scores.
    text = " ".join(found.reason.split())
    text = "".join(char if char.isprintable() else "?" for char in text)[:MAX_REASON]
    return replace(found, reason=text)


def _read(out: Path, cell: GridRecordCell) -> CellScores:
    record = read_record(out, cell.run_id)
    if record is None:
        return CellScores(cell, "its run is not scored")
    if record.get("status") != "ok":
        return CellScores(cell, f"its evaluation ended with status {record.get('status')}")
    skipped = cast(Sequence[object], record.get("skipped") or ())
    if skipped:
        return CellScores(cell, f"its run has no boxes for {len(skipped)} of its scenes")
    evaluated = cast(Sequence[object], record.get("evaluated") or ())
    if sorted(map(str, evaluated)) != scored_scenes(out, cell.run_id):
        return CellScores(cell, "the results of its scenes are not all in the run folder")
    rows = collect_scored(out, cell.run_id)
    if not rows:
        return CellScores(cell, "its evaluation has no scene with results")
    presets = recorded_presets(rows)
    if len(presets) != 1:
        return CellScores(cell, "its scenes were not all scored under one evaluation preset")
    config = rows[0].config or {}
    thresholds = [float(cast(float, t)) for t in cast(Sequence[object], config["thresholds"])]
    totals = aggregate(rows, thresholds)
    maps = {ap_column(t): cast("float | None", totals.get(ap_column(t))) for t in thresholds}
    path = record.get("config_file")
    return CellScores(
        cell, None, maps, config, path if isinstance(path, str) else None, presets[0]
    )


def scores_document(run_id: str, cells: Sequence[CellScores]) -> dict[str, object]:
    """The file's content. ``eval`` and each cell's ``eval`` have the form of a robustness
    sweep's ``sweep.json``; a cell without scores has an empty ``eval`` and its ``reason``."""
    first = next(item for item in cells if item.reason is None)
    name = "default" if dict(first.config) == config_json(DEFAULT_CONFIG) else "config"
    preset = None
    if first.preset is not None:
        name = first.preset[0]
        preset = {"id": name, "sha256": first.preset[1]}
    path = None if preset is not None else first.config_file
    entries: list[dict[str, object]] = []
    for index, item in enumerate(cells):
        scored = {"criterion": item.config.get("criterion"), "mAP": dict(item.maps)}
        entries.append(
            {
                "index": index,
                "run_id": item.cell.run_id,
                "eval": {name: scored} if item.reason is None else {},
                "reason": item.reason,
            }
        )
    return {
        "format": SCORES_FORMAT,
        "format_version": SCORES_VERSION,
        "run_id": run_id,
        "eval": [{"name": name, "path": path, "config": dict(first.config)}],
        "preset": preset,
        "cells": entries,
    }


def grid_scores(args: argparse.Namespace) -> None:
    """``coperceive experiment grid-scores``."""
    out = Path(args.out).expanduser()
    run_id = validate_run_id(str(args.run_id))
    cells = [score_of(out, cell) for cell in read_grid_cells(out, run_id)]
    for index, item in enumerate(cells):
        text = f"not scored, {item.reason}"
        if item.reason is None:
            values = item.maps.items()
            text = ", ".join(f"{k} {'n/a' if v is None else f'{v:.4f}'}" for k, v in values)
        print(f"cell {index}: {item.cell.run_id} {text}; {item.cell.label}")
    scored = [(index, item) for index, item in enumerate(cells) if item.reason is None]
    if not scored:
        raise ExperimentError(
            f"No cell of the grid {run_id!r} has scores yet, so no file was written. See the "
            "tasks with coperceive experiment grid-status, and run this again when a cell has "
            "finished."
        )
    first, reference = scored[0]
    for index, item in scored[1:]:
        if item.rules != reference.rules:
            raise ExperimentError(
                f"Cells {first} and {index} were scored under different evaluation configs or "
                "presets, so their scores cannot stand in one table and no file was written. "
                "Score the runs again under one config with coperceive eval run."
            )
    path = scores_path(out, run_id)
    document = scores_document(run_id, cells)
    write_text_atomic(path, json.dumps(document, indent=2, allow_nan=False) + "\n")
    print(f"wrote {path}: scores of {len(scored)} of {len(cells)} cells")


__all__ = ["CellScores", "grid_scores", "scores_document", "scores_path"]
