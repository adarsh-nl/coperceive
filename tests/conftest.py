# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import struct
from collections.abc import Iterator

import pytest
from coperceive import code_state
from coperceive.diagnostics import shared_objects
from coperceive.model import (
    SCHEMA_VERSION,
    Agent,
    AgentType,
    Annotation,
    Clock,
    ImageRef,
    Modality,
    PointCloud,
    Scene,
    Sensor,
    StampedPose,
)
from coperceive.se3 import SE3


@pytest.fixture(autouse=True)
def no_slurm_resource_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    """``model run --slurm`` reads these two variables. A value in the shell that runs the
    tests must not change the job scripts the tests compare."""
    monkeypatch.delenv("COPERCEIVE_SLURM_GRES", raising=False)
    monkeypatch.delenv("COPERCEIVE_SLURM_CONSTRAINT", raising=False)


@pytest.fixture(autouse=True, scope="session")
def code_without_changes() -> Iterator[None]:
    """A run records the coperceive commit and whether its tree had changes, and a rerun
    compares both. The tests must give the same answer in a checkout that someone is working
    in, so the tree counts as unchanged. Asked once here, as a program asks it once."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(code_state, "uncommitted_changes", _no_changes)
        code_state.running_code.cache_clear()
        code_state.running_code()
        yield
    code_state.running_code.cache_clear()


def _no_changes(_root: object) -> bool:
    return False


def sample_scene() -> Scene:
    vehicle = Agent(
        agent_id="vehicle",
        agent_type=AgentType.VEHICLE,
        poses=(
            StampedPose(0, SE3.identity().translation(0.0, 0.0, 0.0)),
            StampedPose(100_000, SE3.identity().translation(1.0, 0.0, 0.0)),
            StampedPose(200_000, SE3.identity().translation(2.0, 0.0, 0.0)),
        ),
    )
    drone = Agent(
        agent_id="drone",
        agent_type=AgentType.UAV,
        poses=(
            StampedPose(0, SE3.identity().translation(0.0, 0.0, 25.0)),
            StampedPose(100_000, SE3.identity().translation(1.0, 0.0, 25.0)),
            StampedPose(200_000, SE3.identity().translation(2.0, 0.0, 25.0)),
        ),
    )
    box = SE3.identity()
    annotations = (
        Annotation("vehicle", 100_000, "7", "car", (1.0, 0.0, 0.5), (4.0, 2.0, 1.5), box, 1.0),
        Annotation("drone", 100_000, "7", "car", (1.0, 0.0, -24.5), (4.0, 2.0, 1.5), box, 0.8),
        Annotation(
            "drone", 100_000, "9", "pedestrian", (3.0, 1.0, -24.0), (0.5, 0.5, 1.7), box, 1.0
        ),
    )
    cloud = PointCloud(
        agent_id="vehicle",
        sensor_id="lidar_top",
        time_us=100_000,
        count=1,
        xyz_i_f32=struct.pack("<4f", 1.0, 0.0, 0.0, 0.0),
    )
    sensors = (
        Sensor(
            sensor_id="lidar_top",
            agent_id="vehicle",
            modality=Modality.LIDAR,
            body_from_sensor=SE3.identity().translation(0.0, 0.0, 1.1),
        ),
        Sensor(
            sensor_id="front",
            agent_id="vehicle",
            modality=Modality.CAMERA,
            body_from_sensor=SE3.identity(),
            image_width_px=1920,
            image_height_px=1080,
            fx=1000.0,
            fy=1000.0,
            cx=960.0,
            cy=540.0,
        ),
    )
    return Scene(
        schema_version=SCHEMA_VERSION,
        scene_id="synthetic",
        world_frame="ENU",
        clock=Clock(unit="us", scale_note="synthetic 10 Hz"),
        agents=(vehicle, drone),
        sensors=sensors,
        annotations=annotations,
        objects=shared_objects(annotations),
        point_clouds=(cloud,),
        images=(ImageRef("vehicle", "front", 100_000, "vehicle-side/camera/front/000001.png"),),
    )
