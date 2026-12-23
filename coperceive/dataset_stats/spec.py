# SPDX-License-Identifier: Apache-2.0
"""The dataset statistics document: its measures, its fixed bin edges and its checker.

Format ``coperceive-dataset-stats`` version 1, schema
``docs/spec/dataset-stats.schema.json`` (the same file ships in this package).
Every histogram has fixed bin edges (``MEASURES``), so two documents can be
compared bin by bin. A bin holds ``edges[i] <= value < edges[i + 1]``, so a value
on an edge is in the bin that starts there; ``below`` counts the values under the
first edge and ``above`` the values at or over the last edge. This module reads no
scene and imports no table reader, so checking and comparing documents stays light.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import Any, cast

from coperceive.errors import CoperceiveError
from coperceive.evaluation.schemautil import SchemaError, validate_schema

FORMAT = "coperceive-dataset-stats"
FORMAT_VERSION = 1
SCHEMA_FILE = "dataset-stats.schema.json"
#: Where ``coperceive dataset stats`` writes when ``--out`` is not given: beside the
#: scenes, in a folder no scene listing reads (its name starts with a dot).
SIDECAR = Path(".coperceive-index") / "dataset-stats.json"
NOTE = (
    "These statistics describe the scenes listed under scenes. They may be a small "
    "sample of the dataset they come from."
)
MEASURED = "measured"
NOT_RECORDED = "not_recorded"
NOT_APPLICABLE = "not_applicable"

_SHARED = (
    "A shared track is a track id that at least two agents use with one class. This is "
    "how well the agents' boxes and poses agree. It is not sensor noise or pose noise, "
    "which the scenes do not record."
)
NO_SHARED = "No track id is shared by two agents in these scenes."
SHARED_APART = "No shared track has boxes of two agents at one time that can be compared."
ONE_AGENT = "No scene has two agents with poses."
NO_BOXES = "These scenes have no boxes."
NO_POSE_AT_BOX = "No box has a pose of its agent at exactly its time."
NO_STEP = "No agent has two poses."
#: What the counts and count tables of a document mean. Written into every document.
DEFINITIONS = {
    "totals": (
        "scenes: scene folders that were read. samples: distinct pose times of a scene, "
        "added up over the scenes. agents: agents, counted once per scene. boxes: boxes of "
        "all agents, so an object that two agents have a box for counts twice."
    ),
    "adapters": "Scenes per adapter name. unknown: the scene folder records no adapter.",
    "agent_types": "Agents per type, counted once per scene.",
    "classes": "Boxes per class name, as the scenes write it.",
    "unreadable": (
        "Scene folders that could not be read, by folder name and kind of error. No number "
        "in this document includes them."
    ),
}


class DatasetStatsError(CoperceiveError):
    """Statistics could not be computed, or a statistics document does not check out."""


@dataclass(frozen=True)
class Measure:
    """One distribution in the document. ``whole`` values are whole numbers (counts)."""

    name: str
    title: str
    unit: str
    edges: tuple[float, ...]
    definition: str
    empty_status: str
    empty_reason: str
    whole: bool = False


_COUNT_EDGES = (1, 2, 3, 4, 5, 6, 7, 8)
_SMALL_ERROR_EDGES = (0, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5)

MEASURES: tuple[Measure, ...] = (
    Measure(
        "agents_per_scene",
        "Agents per scene",
        "agents",
        _COUNT_EDGES,
        "Agents in one scene. One value per scene.",
        NOT_APPLICABLE,
        "No scene was read.",
        whole=True,
    ),
    Measure(
        "agents_per_sample",
        "Agents per sample",
        "agents",
        _COUNT_EDGES,
        "Agents that have a pose at exactly the time of one sample. One value per sample.",
        NOT_APPLICABLE,
        "No scene has a pose.",
        whole=True,
    ),
    Measure(
        "boxes_per_agent_sample",
        "Boxes per agent and time",
        "boxes",
        (0, 1, 2, 5, 10, 20, 50, 100, 200),
        "Boxes one agent has at one of its times: each of its pose times (0 when it has no "
        "box then) and any other time it has a box. One value per agent and time.",
        NOT_APPLICABLE,
        "No scene has a pose or a box.",
        whole=True,
    ),
    Measure(
        "object_range_m",
        "Object range",
        "m",
        (0, 10, 20, 30, 40, 50, 60, 70, 80, 100, 120, 150, 200),
        "Distance in the world x-y plane from the annotating agent to the centre of one of "
        "its boxes, at the time of the box. One value per box. A box whose agent has no "
        "pose at exactly that time is left out.",
        NOT_RECORDED,
        NO_BOXES,
    ),
    Measure(
        "box_length_m",
        "Box length",
        "m",
        (0, 0.5, 1, 1.5, 2, 3, 4, 5, 6, 8, 10, 12, 15, 20),
        "Length of one box of this class. One value per box.",
        NOT_RECORDED,
        NO_BOXES,
    ),
    Measure(
        "box_width_m",
        "Box width",
        "m",
        (0, 0.25, 0.5, 0.75, 1, 1.5, 2, 2.5, 3, 4),
        "Width of one box of this class. One value per box.",
        NOT_RECORDED,
        NO_BOXES,
    ),
    Measure(
        "box_height_m",
        "Box height",
        "m",
        (0, 0.5, 1, 1.5, 2, 2.5, 3, 3.5, 4, 5),
        "Height of one box of this class. One value per box.",
        NOT_RECORDED,
        NO_BOXES,
    ),
    Measure(
        "pose_interval_ms",
        "Time between poses",
        "ms",
        (0, 20, 40, 60, 80, 100, 120, 150, 200, 300, 500, 1000),
        "Time between two consecutive poses of one agent.",
        NOT_APPLICABLE,
        NO_STEP,
    ),
    Measure(
        "nominal_rate_hz",
        "Nominal rate",
        "Hz",
        (0, 1, 2, 5, 8, 12, 16, 25, 35, 50, 100),
        "One million divided by the most common pose interval of one agent in "
        "microseconds. One value per agent and scene. An agent with fewer than two poses "
        "is left out.",
        NOT_APPLICABLE,
        NO_STEP,
    ),
    Measure(
        "cross_agent_time_difference_ms",
        "Time to the nearest pose of another agent",
        "ms",
        (0, 1, 5, 10, 20, 50, 100, 200, 500, 1000),
        "For every pose of a scene's reference agent (its first vehicle with poses, else "
        "its first agent with poses), the absolute time to the nearest pose of each other "
        "agent. A pair further apart than nearest_tolerance_us (under timing) is left out.",
        NOT_APPLICABLE,
        ONE_AGENT,
    ),
    Measure(
        "pose_step_speed_m_s",
        "Speed between poses",
        "m/s",
        (0, 0.5, 1, 2, 5, 10, 15, 20, 30, 40, 60),
        "Distance between two consecutive poses of one agent divided by the time between them.",
        NOT_APPLICABLE,
        NO_STEP,
    ),
    Measure(
        "shared_track_centre_error_m",
        "Centre error on shared tracks",
        "m",
        _SMALL_ERROR_EDGES,
        "Distance between the world centres of two agents' boxes of one shared track at "
        "one time. " + _SHARED,
        NOT_RECORDED,
        NO_SHARED,
    ),
    Measure(
        "shared_track_yaw_error_deg",
        "Yaw error on shared tracks",
        "deg",
        (0, 0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 45, 90, 180),
        "Absolute difference in world yaw, 0 to 180 degrees, between two agents' boxes of "
        "one shared track at one time. " + _SHARED,
        NOT_RECORDED,
        NO_SHARED,
    ),
    Measure(
        "shared_track_size_error_m",
        "Size error on shared tracks",
        "m",
        _SMALL_ERROR_EDGES,
        "Largest absolute difference among the length, width and height of two agents' "
        "boxes of one shared track at one time. " + _SHARED,
        NOT_RECORDED,
        NO_SHARED,
    ),
)
BY_NAME = {measure.name: measure for measure in MEASURES}
PER_CLASS = ("box_length_m", "box_width_m", "box_height_m")
TIMING = (
    "From the pose times of each agent. agents_timed: agents with at least two poses, "
    "counted once per scene. intervals: pairs of consecutive poses. gaps: intervals "
    "longer than gap_factor times the agent's most common interval. missing_frames: "
    "samples those gaps would have held at that interval. cross_agent_queries: poses of "
    "each scene's reference agent times its other agents. cross_agent_misses: queries "
    "where the other agent has no pose within sync_tolerance_us microseconds of that time "
    "(0: at exactly that time). nearest_tolerance_us: how far away, in microseconds, the "
    "nearest pose of the other agent may be to count for cross_agent_time_difference_ms."
)


def dump_stats(document: dict[str, object]) -> str:
    """The document as text. The same document always gives the same text."""
    return json.dumps(document, indent=2, ensure_ascii=False) + "\n"


def write_text(path: Path, text: str) -> None:
    """Write ``text`` as UTF-8 with ``\\n`` line ends on every system, making the folder.

    A character UTF-8 cannot hold (half of a surrogate pair, which a scene id read from
    JSON or a label typed as raw bytes can carry) is written as ``\\udXXX``. In JSON that
    reads back as the same character, so nothing is lost and a long run never ends in an
    encoding error.
    """
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", errors="backslashreplace", newline="\n")
    except OSError as exc:
        reason = exc.strerror or type(exc).__name__
        raise DatasetStatsError(
            f"Cannot write {path}: {reason}. Choose a place you can write to."
        ) from None


def schema_text() -> str:
    """The schema shipped with this package (the same file as ``docs/spec``)."""
    return files("coperceive.dataset_stats").joinpath(SCHEMA_FILE).read_text(encoding="utf-8")


def check_stats(document: object, *, source: str = "The statistics document") -> dict[str, Any]:
    """Return ``document`` when it is a version 1 statistics document, else raise.

    The schema is checked first, then what a schema cannot say: the totals are what the
    scenes and count tables add up to, the measures are exactly this version's (one row
    each, the box sizes once per class), bin edges are the ones this version fixes, the
    bins add up, and a measure or coverage block without values has no numbers.
    """
    advice = "Make it again with `coperceive dataset stats`."
    if not isinstance(document, dict):
        raise DatasetStatsError(f"{source} is not a JSON object. {advice}")
    checked = cast(dict[str, Any], document)
    if checked.get("format") != FORMAT:
        raise DatasetStatsError(
            f"{source} is not a dataset statistics document (its format is not {FORMAT}). "
            "Pass a file written by `coperceive dataset stats`."
        )
    version = checked.get("format_version")
    if version != FORMAT_VERSION:
        raise DatasetStatsError(
            f"{source} has format version {version!r}. This coperceive reads version "
            f"{FORMAT_VERSION}. {advice}"
        )
    try:
        validate_schema(checked, json.loads(schema_text()))
    except SchemaError as exc:
        raise DatasetStatsError(f"{source} does not match its schema: {exc}. {advice}") from None
    scenes, totals, classes = checked["scenes"], checked["totals"], checked["classes"]
    if totals["scenes"] != len(scenes):
        raise DatasetStatsError(f"{source}: totals.scenes is not the number of scenes. {advice}")
    added_up = {
        "scenes": {sum(checked["adapters"].values())},
        "samples": {sum(row["samples"] for row in scenes)},
        "agents": {sum(row["agents"] for row in scenes), sum(checked["agent_types"].values())},
        "boxes": {sum(row["boxes"] for row in scenes), sum(classes.values())},
    }
    for key, sums in added_up.items():
        if sums != {totals[key]}:
            raise DatasetStatsError(
                f"{source}: totals.{key} is not what its scenes and count tables add up to. "
                f"{advice}"
            )
    for name, block in checked["coverage"].items():
        has = block["with_value"] > 0
        agree = (
            (block["status"] == MEASURED)
            == has
            == (block["share"] is not None)
            == (block["reason"] is None)
        )
        if (
            not agree
            or block["boxes"] != totals["boxes"]
            or block["with_value"] > block["boxes"]
            or (has and block["share"] != block["with_value"] / block["boxes"])
        ):
            raise DatasetStatsError(
                f"{source}, coverage.{name}: its status, reason and counts do not agree. {advice}"
            )
    seen: set[tuple[str, str | None]] = set()
    for row in checked["measures"]:
        key = (row["name"], row["class"])
        where = f"{source}, measure {row['name']}"
        measure = BY_NAME.get(row["name"])
        histogram = row["histogram"]
        count = row["summary"]["count"]
        if measure is None or key in seen:
            raise DatasetStatsError(f"{where}: unknown or repeated measure. {advice}")
        seen.add(key)
        measured = row["status"] == MEASURED
        if not measured == (histogram is not None) == (count > 0) == (row["reason"] is None):
            raise DatasetStatsError(
                f"{where}: its status, reason and values do not agree. {advice}"
            )
        if histogram is None:
            continue
        if histogram["edges"] != list(measure.edges):
            raise DatasetStatsError(
                f"{where}: its bin edges are not the edges of format version "
                f"{FORMAT_VERSION}. {advice}"
            )
        binned = sum(histogram["counts"]) + histogram["below"] + histogram["above"]
        if len(histogram["counts"]) != len(measure.edges) - 1 or binned != count:
            raise DatasetStatsError(f"{where}: its bins do not add up to its count. {advice}")
    expected = {
        (measure.name, category)
        for measure in MEASURES
        for category in (classes if measure.name in PER_CLASS else (None,))
    }
    if seen != expected:
        raise DatasetStatsError(
            f"{source}: its measures are not one row for each measure of format version "
            f"{FORMAT_VERSION}, the box sizes once for each class under classes. {advice}"
        )
    return checked
