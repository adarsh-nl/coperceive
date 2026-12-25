# SPDX-License-Identifier: Apache-2.0
"""Response model of ``GET /api/predictions/{run_id}/failures``.

``failures`` is the ``coperceive-failures`` document (``docs/spec/failures.schema.json``),
version 1 or 2, declared so the OpenAPI document and the generated TypeScript types cover
it. It is built by :func:`coperceive.evaluation.commands.failures_document`, the function
``coperceive eval failures`` prints; a test holds the route's document equal to the
command's output, so a key missing here fails there. The version 2 keys are optional and
left out of a version 1 document (the route drops unset keys).
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class FailureWeightsModel(BaseModel):
    class_weights: dict[str, float]
    default_class_weight: float
    vru_classes: list[str]
    vru_weight: float
    near_m: float
    mid_m: float
    near_weight: float
    mid_weight: float
    far_weight: float
    unknown_distance_weight: float
    vru_within_m: float
    ghost_m: float
    duplicate_iou: float
    loc_centre_m: float
    loc_yaw_deg: float
    far_miss_m: float
    occluded_visibility_below: float


class FailureEvidence(BaseModel):
    count: int
    object_ids: list[str]
    distances_m: list[float | None]
    centre_errors_m: list[float | None]
    yaw_errors_deg: list[float | None]


class FailurePlace(BaseModel):
    scene_id: str
    time_us: int
    agent_id: str
    source: str


class FailureFrame(FailurePlace):
    rank: int
    badness: float
    tags: list[str]
    object_ids: list[str]
    evidence: dict[str, FailureEvidence]


class FailureTotals(BaseModel):
    frames: int
    failing_frames: int
    misses: int
    false_positives: int
    badness: float


class FailureBucket(BaseModel):
    bucket: str
    misses: int
    false_positives: int
    badness: float
    frames: int
    frame_ids: list[str]


class FailureCause(BaseModel):
    needs: Literal["stored scores", "scene tables"]
    unit: str | None
    edges: list[float] | None
    buckets: list[FailureBucket]


class FailingFrame(FailurePlace):
    frame_id: str
    rank: int | None
    badness: float
    misses: int
    false_positives: int
    pose_disagreement_m: float | None
    timing_gap_ms: float | None


class FailureGroups(BaseModel):
    unit: str
    by: list[str]
    run_perturbation: dict[str, Any] | None
    causes: dict[str, FailureCause]
    failing_frames: list[FailingFrame]


class FailureListSummary(BaseModel):
    compared_frames: int
    worse: int
    better: int
    unchanged: int
    outputs_only_here: int
    outputs_only_in_reference: int


class FailureListRow(FailurePlace):
    rank: int
    frame_id: str
    value: float
    badness: float
    reference: float | None
    tags: list[str]
    object_ids: list[str]


class FailureList(BaseModel):
    name: Literal["tag", "bucket", "fusion-worse", "run-delta"]
    selector: str | None
    description: str
    against: str | None
    total: int
    summary: FailureListSummary | None
    rows: list[FailureListRow]


class FailuresDocument(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    format: Literal["coperceive-failures"]
    format_version: Literal[1, 2]
    run_id: str
    formula: str
    weights: FailureWeightsModel
    latency_compared: bool
    frames: list[FailureFrame]
    distance_source: Literal["scene", "outcomes", "unavailable"] | None = None
    totals: FailureTotals | None = None
    groups: FailureGroups | None = None
    list_: FailureList | None = Field(default=None, alias="list")


class FailureMinerView(BaseModel):
    """The document, the ``note:`` and ``warning:`` lines the command prints beside it, and
    the agent the ``against`` run leaves out (see ``coperceive.evalview.run_failures``)."""

    failures: FailuresDocument
    notes: list[str]
    against_without_agent: str | None
