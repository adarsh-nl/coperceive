# SPDX-License-Identifier: Apache-2.0
"""Request and response models of the fault studio's two routes.

``POST /api/scenes/{scene_id}/fault-preview`` answers with the document
:func:`coperceive.robustness.preview.fault_preview` builds, and
``GET /api/fault-studio/models`` with :func:`coperceive.models.faults.fault_models`. They are
declared so the OpenAPI document and the generated TypeScript types cover both bodies; a test
holds each model equal to the document it describes.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

_INT64 = 2**63


class FaultPreviewRequest(BaseModel):
    """A fault spec and a frame. ``spec`` is the text ``--perturb`` takes (JSON object or
    ``key=value`` pairs); ``plugin`` and ``model`` make the ego the one that model's rule
    picks, and ``ego_agent`` names the ego (with a model: the value of its ego option)."""

    model_config = ConfigDict(extra="forbid")

    time_us: int = Field(strict=True, ge=-_INT64, le=_INT64 - 1)
    spec: str = Field(min_length=1, max_length=65536)
    plugin: str | None = None
    model: str | None = None
    ego_agent: str | None = None


class PreviewPose(BaseModel):
    """A pose, world from body or world from sensor: a unit quaternion and metres."""

    qw: float
    qx: float
    qy: float
    qz: float
    tx: float
    ty: float
    tz: float


class PreviewPoseError(BaseModel):
    """The sent pose minus the recorded pose of its sample."""

    x_m: float
    y_m: float
    z_m: float
    xy_m: float
    yaw_deg: float


class PreviewCalibration(BaseModel):
    """The LiDAR calibration error applied to the sent sweep: metres, then degrees."""

    x: float
    y: float
    z: float
    roll: float
    pitch: float
    yaw: float


class PreviewSensor(BaseModel):
    sensor_id: str
    modality: str
    dropped: bool
    lidar_calibration: PreviewCalibration | None
    data_time_us: int | None
    points: int | None
    recorded: bool
    sent: bool
    read_by_model: bool | None
    world_from_sensor: PreviewPose | None
    world_from_sensor_sent: PreviewPose | None
    move: PreviewPose | None


class PreviewAgent(BaseModel):
    agent_id: str
    agent_type: str
    ego: bool
    faults: dict[str, object] | None
    state: Literal["ego", "sent", "packet_lost", "left_out", "no_pose"]
    source_time_us: int | None
    delay_us: int | None
    true_pose: PreviewPose | None
    source_pose: PreviewPose | None
    sent_pose: PreviewPose | None
    pose_error: PreviewPoseError | None
    sensors: list[PreviewSensor]


class PreviewModel(BaseModel):
    plugin: str
    key: str


class FaultPreview(BaseModel):
    format: Literal["coperceive-fault-preview"]
    format_version: Literal[1]
    scene_id: str
    time_us: int
    spec: str
    spec_version: int
    ego_agent_id: str
    ego_rule: str
    model: PreviewModel | None
    warnings: list[str]
    agents: list[PreviewAgent]


class FaultModelEgo(BaseModel):
    option: str | None
    first_of_type: str | None


class FaultModel(BaseModel):
    key: str
    title: str | None
    dataset: str | None
    modalities: list[str]
    agent_types: list[str] | None
    frame_inputs: list[str] | None
    faults: Literal["applied", "refused", "not_declared"]
    reason: str | None
    summary: str
    recompute: Literal["cluster_job"] | None
    gpu: bool
    ego: FaultModelEgo | None
    repairs: list[str]


class FaultRepair(BaseModel):
    """A method ``--repair`` accepts; ``options`` are the defaults a run records. A package's
    method has only its name here: listing never imports it."""

    name: str
    source: Literal["builtin", "package"]
    version: str | None
    modalities: list[str] | None
    options: dict[str, str] | None


class FaultPlugin(BaseModel):
    name: str
    error: str | None
    models: list[FaultModel]


class FaultModels(BaseModel):
    format: Literal["coperceive-fault-models"]
    format_version: Literal[1]
    plugins: list[FaultPlugin]
    repairs: list[FaultRepair]
