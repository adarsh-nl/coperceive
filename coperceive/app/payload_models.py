# SPDX-License-Identifier: Apache-2.0
"""Response model of ``GET /api/scenes/{scene_id}/payload-sizes``.

Declared so the OpenAPI document and the generated TypeScript types cover the body, which
:func:`coperceive.payload_sizes.measure_payloads` builds; a test holds the two equal, so a
key missing here fails there. A ``None`` in a size list is a sample that was not measured.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel


class PayloadBoxesFrom(BaseModel):
    kind: Literal["run", "annotations"]
    run_id: str | None
    source: str | None


class PayloadSerialisation(BaseModel):
    bytes_per_item: int
    text: str


class PayloadFeaturesText(BaseModel):
    text: str


class PayloadSerialisations(BaseModel):
    raw_points: PayloadSerialisation
    boxes: PayloadSerialisation
    features: PayloadFeaturesText


class PayloadFeaturesFrom(BaseModel):
    run_id: str
    # Bits per transmitted value: 32 for float32, fewer for codes of that many bits.
    bits: int
    layers: list[str]


class PayloadPoints(BaseModel):
    note: str | None
    bytes: list[int | None]
    points: list[int | None]
    sweeps: list[int | None]


class PayloadBoxes(BaseModel):
    note: str | None
    bytes: list[int | None]
    boxes: list[int | None]
    # Why a sample is missing when the agent's note is null: no pose and no box there
    # (not_recorded), or a pose but the source holds no box of any agent there (not_covered;
    # for a run, no single box).
    missing: list[Literal["not_recorded", "not_covered"] | None]


class PayloadFeatures(BaseModel):
    note: str | None
    bytes: list[int | None]
    # Why a sample has no bytes when the note is null: the agent has no pose there
    # (not_recorded), the run has no sizes there (not_answered), or the agent received there
    # (receiver), so it sent nothing and no measurement is missing.
    missing: list[Literal["not_recorded", "not_answered", "receiver"] | None]


class PayloadAgent(BaseModel):
    agent_id: str
    agent_type: str
    display_name: str | None
    raw_points: PayloadPoints
    boxes: PayloadBoxes
    features: PayloadFeatures


class PayloadSizes(BaseModel):
    format: Literal["coperceive-payload-sizes"]
    format_version: Literal[1]
    scene_id: str
    times_us: list[int]
    boxes_from: PayloadBoxesFrom
    # Null when no transmitted sizes can be read; every agent's features.note says why.
    features_from: PayloadFeaturesFrom | None
    serialisations: PayloadSerialisations
    agents: list[PayloadAgent]
