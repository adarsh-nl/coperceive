# SPDX-License-Identifier: Apache-2.0
"""Response models of the agent-contribution routes (``coperceive.contributionview``).

Declared so the OpenAPI document and the generated TypeScript types cover the bodies. The
values are those of the document ``coperceive eval contribution report`` writes
(``docs/spec/contribution.schema.json``); a test holds each route's body equal to the
document's own values, so a key missing here fails there.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

Change = Literal["kept", "moved", "lost", "gained"]
Status = Literal["tp", "fp"]


class ContributionPreset(BaseModel):
    id: str
    sha256: str


class ContributionEvaluation(BaseModel):
    protocol: str
    preset: ContributionPreset | None
    thresholds: list[float]
    display_threshold: float


class ContributionMeasure(BaseModel):
    name: str
    unit: str
    formula: str


class ContributionMetrics(BaseModel):
    tp: int | None
    fp: int | None
    miss: int | None
    precision: float | None
    recall: float | None
    ap: dict[str, float | None] = Field(description="Mean AP per threshold key.")


class ContributionCounts(BaseModel):
    kept: int
    moved: int
    lost: int
    gained: int
    changed_without_agent: int


class _Terms(BaseModel):
    frames_with_agent: int
    net_detections: int
    measure: float | None
    counts: ContributionCounts
    all: ContributionMetrics
    without: ContributionMetrics
    difference: ContributionMetrics


class ContributionOutput(_Terms):
    agent_id: str
    source: str
    ego_result: bool
    frames: int


class ContributionScene(BaseModel):
    ego: str
    outputs: list[ContributionOutput]


class ContributionAgent(_Terms):
    agent_id: str
    run: str
    scene: ContributionScene | None
    not_run: Literal["ego", "agent type", "model ego"] | None
    change_times_us: list[int]


class ContributionView(BaseModel):
    clean_run: str
    scene_id: str
    evaluation: ContributionEvaluation
    moved_m: float
    difference: str
    measure: ContributionMeasure
    agents: list[ContributionAgent]


class ContributionBox(BaseModel):
    center: list[float]
    size_lwh: list[float]
    pose: dict[str, float]
    lines: list[float]


class ContributionChange(BaseModel):
    output_agent_id: str
    source: str
    time_us: int
    category: str
    change: Change
    agent_present: bool
    row_all: int | None
    row_without: int | None
    score_all: float | None
    score_without: float | None
    status_all: Status | None
    status_without: Status | None
    shift_m: float | None
    box_all: ContributionBox | None
    box_without: ContributionBox | None


class ContributionFrame(BaseModel):
    clean_run: str
    agent_id: str
    run: str
    scene_id: str
    time_us: int
    changes: list[ContributionChange]
