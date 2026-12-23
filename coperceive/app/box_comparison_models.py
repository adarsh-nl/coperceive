# SPDX-License-Identifier: Apache-2.0
"""Response model of ``GET /api/scenes/{scene_id}/predictions/{run_id}/box-comparison``.

The same shape as ``docs/spec/box-comparison.schema.json``, declared so the OpenAPI
document and the generated TypeScript types cover the body. The document itself is built
by :func:`coperceive.evaluation.box_comparison.build_box_comparison`; a test holds the
route's body equal to it, so a key missing here fails there.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

GtStatus = Literal["tp", "miss", "ignored", "absent"]
Difference = Literal["both", "only_a", "only_b", "neither", "excluded"]


class BoxComparisonPreset(BaseModel):
    id: str
    sha256: str


class BoxComparisonRun(BaseModel):
    run_id: str
    preset: BoxComparisonPreset | None
    display_threshold: float | None
    score_threshold: float | None
    records: Literal["outcomes", "matches"]


class BoxComparisonRuns(BaseModel):
    a: BoxComparisonRun
    b: BoxComparisonRun


class BoxComparisonProtocol(BaseModel):
    label: str
    legacy: bool
    criterion: str
    iou: str | None
    ranking_scope: str
    gt_scope: str
    comm_range_m: float | None


class BoxComparisonDifferences(BaseModel):
    both: int
    only_a: int
    only_b: int
    neither: int
    excluded: int


class BoxComparisonRunCounts(BaseModel):
    tp: int
    fp: int
    miss: int
    ignored_gt: int
    ignored_predictions: int
    below_threshold: int


class BoxComparisonCounts(BaseModel):
    differences: BoxComparisonDifferences
    a: BoxComparisonRunCounts
    b: BoxComparisonRunCounts


class BoxComparisonGroundTruth(BaseModel):
    key: str
    row: int
    track_id: str | None
    category: str
    distance_m: float | None
    distance_bin: str
    visibility: float | None
    occlusion: str
    a: GtStatus
    b: GtStatus
    difference: Difference


class BoxComparisonPrediction(BaseModel):
    row: int
    category: str
    score: float | None
    status: Literal["tp", "fp"]
    gt_row: int | None


class BoxComparisonPredictions(BaseModel):
    a: list[BoxComparisonPrediction]
    b: list[BoxComparisonPrediction]


class BoxComparisonFrame(BaseModel):
    time_us: int
    ground_truth: list[BoxComparisonGroundTruth]
    predictions: BoxComparisonPredictions
    counts: BoxComparisonCounts


class BoxComparisonClassAp(BaseModel):
    ap: float | None
    n_objects: int
    note: str | None


class BoxComparisonAp(BaseModel):
    mean: float | None
    n_objects: int
    note: str | None
    by_class: dict[str, BoxComparisonClassAp]


class BoxComparisonBinRun(BaseModel):
    n_objects: int
    ap: dict[str, BoxComparisonAp]


class BoxComparisonBinRuns(BaseModel):
    a: BoxComparisonBinRun
    b: BoxComparisonBinRun


class BoxComparisonDelta(BaseModel):
    mean: float | None
    by_class: dict[str, float | None]


class BoxComparisonBin(BaseModel):
    bin: str
    runs: BoxComparisonBinRuns
    delta_b_minus_a: dict[str, BoxComparisonDelta]
    differences: BoxComparisonDifferences


class BoxComparisonBreakdowns(BaseModel):
    distance: list[BoxComparisonBin]
    occlusion: list[BoxComparisonBin]


class BoxComparisonOutput(BaseModel):
    agent_id: str
    source: str
    frames: list[BoxComparisonFrame]
    totals: BoxComparisonCounts
    breakdowns: BoxComparisonBreakdowns


class BoxComparisonOutputRef(BaseModel):
    agent_id: str
    source: str


class BoxComparisonOnlyIn(BaseModel):
    a: list[BoxComparisonOutputRef]
    b: list[BoxComparisonOutputRef]


class BoxComparison(BaseModel):
    format: Literal["coperceive-box-comparison"]
    format_version: Literal[1]
    scene_id: str
    runs: BoxComparisonRuns
    thresholds: list[float]
    protocol: BoxComparisonProtocol
    notes: list[str]
    distance_source: Literal["outcomes", "unavailable"]
    distance_edges_m: list[float]
    visibility_edges: list[float]
    outputs: list[BoxComparisonOutput]
    outputs_only_in: BoxComparisonOnlyIn
