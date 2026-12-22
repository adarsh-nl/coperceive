# SPDX-License-Identifier: Apache-2.0
"""Version 1 perturbation specs must not move: JSON, canonical text, digests, cell ids, draws.

Every literal in this file was produced by the code as it was before the spec gained
version 2 (the per-agent ``agents`` block). Run ids, cached scenes and the documents of
existing runs depend on these values, so the file passes on the code before that change
and after it. Changing a literal here is a breaking change for version 1 users.

The hashed documents use only exactly representable poses and uniform draws (agent
dropout, the agent cap, latency, packet loss), so their bytes do not depend on the
platform's ``log`` and ``cos``. The files are written as text, so on Windows their line
ends are CRLF; the digests are of the content with LF line ends, and the test folds CRLF to
LF before hashing. Gaussian pose noise is pinned by re-deriving the draws in the documented
order instead.
"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

import pytest
from coperceive.diagnostics import shared_objects
from coperceive.model import (
    SCHEMA_VERSION,
    Agent,
    AgentType,
    Annotation,
    Clock,
    Scene,
    StampedPose,
)
from coperceive.models.spec import load_manifest, manifest_sha256, select_model
from coperceive.robustness.apply import (
    decide,
    export_perturbed_inputs,
    frame_rng,
    standard_normal,
)
from coperceive.robustness.spec import PerturbationError, PerturbationSpec, load_perturbation
from coperceive.robustness.sweep import SweepOptions, default_eval, load_grid, run_id_for
from coperceive.se3 import SE3

SWEEP_MANIFEST = Path(__file__).parent / "fake_model_plugin" / "sweep-model.yaml"

FULL = PerturbationSpec(
    seed=7,
    latency_frames=2,
    latency_ms=50.0,
    packet_loss=0.25,
    pose_noise_xy=0.2,
    pose_noise_yaw=1.5,
    max_agents=3,
    agent_dropout=0.125,
)
FULL_CANONICAL = (
    "latency_frames=2,latency_ms=50,packet_loss=0.25,pose_noise_xy=0.2,"
    "pose_noise_yaw=1.5,max_agents=3,agent_dropout=0.125,seed=7"
)
FULL_FILE = """{
  "seed": 7,
  "latency_frames": 2,
  "latency_ms": 50.0,
  "packet_loss": 0.25,
  "pose_noise_xy": 0.2,
  "pose_noise_yaw": 1.5,
  "max_agents": 3,
  "agent_dropout": 0.125
}
"""
DEFAULT_FILE = """{
  "seed": 0,
  "latency_frames": null,
  "latency_ms": null,
  "packet_loss": null,
  "pose_noise_xy": null,
  "pose_noise_yaw": null,
  "max_agents": null,
  "agent_dropout": null
}
"""
# sha256 of the two files `export_perturbed_inputs` writes for DRAWS over `_scene()`, with
# LF line ends.
DRAWS = PerturbationSpec(
    seed=11, latency_frames=1, packet_loss=0.3, max_agents=3, agent_dropout=0.3
)
DRAWS_PERTURBATION_SHA256 = "ab0aaf6872d985e8791bced559b12123479b6f54185eff849cfbb8c9401e19b0"
DRAWS_FRAMES_SHA256 = "1394dbdd4a5704251bde60bc70f2391cedda7aa170d94ba7887eed3cfebee6ca"


def _pose(time_us: int, x: float, y: float) -> StampedPose:
    return StampedPose(time_us, SE3.identity().translation(x, y, 0.5))


def _scene() -> Scene:
    """Four agents on exact coordinates, five samples at 10 Hz. Synthetic."""
    times = (0, 100_000, 200_000, 300_000, 400_000)
    agents = (
        Agent("ego", AgentType.VEHICLE, tuple(_pose(t, t / 100_000, 0.0) for t in times)),
        Agent("car", AgentType.VEHICLE, tuple(_pose(t, 8.0 + t / 100_000, 4.0) for t in times)),
        Agent("uav", AgentType.UAV, tuple(_pose(t, 16.0, -2.0 - t / 100_000) for t in times)),
        Agent("mast", AgentType.INFRASTRUCTURE, tuple(_pose(t, 64.0, 8.0) for t in times)),
    )
    annotations = (
        Annotation("ego", 0, "1", "car", (1.0, 0.0, 0.0), (4.0, 2.0, 1.5), SE3.identity()),
    )
    return Scene(
        SCHEMA_VERSION,
        "golden",
        "world",
        Clock("us", "version 1 golden fixture"),
        agents,
        (),
        annotations,
        shared_objects(annotations),
    )


def test_the_v1_json_object_is_the_flat_eight_keys_in_this_order() -> None:
    assert list(FULL.to_json().items()) == [
        ("seed", 7),
        ("latency_frames", 2),
        ("latency_ms", 50.0),
        ("packet_loss", 0.25),
        ("pose_noise_xy", 0.2),
        ("pose_noise_yaw", 1.5),
        ("max_agents", 3),
        ("agent_dropout", 0.125),
    ]
    assert json.dumps(FULL.to_json(), indent=2) + "\n" == FULL_FILE
    assert json.dumps(PerturbationSpec().to_json(), indent=2) + "\n" == DEFAULT_FILE
    assert "format" not in FULL.to_json() and "format_version" not in FULL.to_json()


@pytest.mark.parametrize(
    ("spec", "text"),
    [
        (FULL, FULL_CANONICAL),
        (PerturbationSpec(), "seed=0"),
        (PerturbationSpec(seed=3, pose_noise_xy=1e-05), "pose_noise_xy=1e-05,seed=3"),
        (
            PerturbationSpec(seed=12, latency_ms=0.5, packet_loss=1),
            "latency_ms=0.5,packet_loss=1,seed=12",
        ),
        (
            PerturbationSpec(pose_noise_yaw=2.0, agent_dropout=0),
            "pose_noise_yaw=2,agent_dropout=0,seed=0",
        ),
        (PerturbationSpec(max_agents=1, latency_frames=0), "latency_frames=0,max_agents=1,seed=0"),
    ],
)
def test_the_v1_canonical_text_is_unchanged(spec: PerturbationSpec, text: str) -> None:
    assert spec.canonical() == text
    assert PerturbationSpec.parse(text) == spec
    assert load_perturbation(text) == spec
    assert load_perturbation(json.dumps(spec.to_json())) == spec
    assert PerturbationSpec.from_json(spec.to_json()).canonical() == text


def test_v1_parsing_refuses_what_it_refused_before() -> None:
    with pytest.raises(PerturbationError, match="unknown perturbation key 'pose_noise'"):
        PerturbationSpec.parse("pose_noise=1")
    with pytest.raises(PerturbationError, match="unknown perturbation key 'jitter'"):
        PerturbationSpec.from_json({"jitter": 1})
    with pytest.raises(PerturbationError, match="packet_loss must be >= 0.0 <= 1.0"):
        PerturbationSpec(packet_loss=1.5)
    with pytest.raises(PerturbationError, match="seed must be an integer >= 0"):
        PerturbationSpec(seed=-1)
    with pytest.raises(PerturbationError, match="is repeated"):
        PerturbationSpec.parse("seed=1,seed=2")


def test_the_v1_exported_files_have_the_same_bytes(tmp_path: Path) -> None:
    export_perturbed_inputs(_scene(), DRAWS, tmp_path, ego_agent_id="ego")
    spec_bytes = (tmp_path / "perturbation.json").read_bytes().replace(b"\r\n", b"\n")
    frames_bytes = (tmp_path / "frames.json").read_bytes().replace(b"\r\n", b"\n")
    document = json.loads(frames_bytes)
    assert document["format"] == "coperceive-perturbed-inputs"
    assert document["format_version"] == 1
    assert document["perturbation"] == DRAWS.to_json()
    assert sorted(document["frames"][0]["agents"][0]) == [
        "agent_id",
        "message",
        "pose",
        "present",
        "source_time_us",
    ]
    assert hashlib.sha256(spec_bytes).hexdigest() == DRAWS_PERTURBATION_SHA256
    assert hashlib.sha256(frames_bytes).hexdigest() == DRAWS_FRAMES_SHA256


def test_the_v1_draw_order_is_dropout_then_packet_loss_then_noise_per_agent() -> None:
    """Re-derive one frame from the shared generator in the documented order."""
    scene = _scene()
    spec = PerturbationSpec(
        seed=5, packet_loss=0.0, pose_noise_xy=0.5, pose_noise_yaw=2.0, agent_dropout=0.0
    )
    rng = frame_rng(5, "golden", 200_000)
    for _agent in ("car", "uav", "mast"):  # agent dropout: one uniform each, scene order
        rng.random()
    for _agent in ("car", "uav", "mast"):  # packet loss: one uniform each, scene order
        rng.random()
    decisions = {item.agent_id: item for item in decide(scene, 200_000, spec, "ego")}
    assert decisions["ego"].pose == scene.agent("ego").poses[2].world_from_body
    for agent_id in ("car", "uav", "mast"):  # noise: x, y, then yaw, one agent after another
        dx = standard_normal(rng) * 0.5
        dy = standard_normal(rng) * 0.5
        yaw = standard_normal(rng) * 2.0
        stored = scene.agent(agent_id).poses[2].world_from_body
        pose = decisions[agent_id].pose
        assert pose is not None
        assert (pose.tx, pose.ty, pose.tz) == (stored.tx + dx, stored.ty + dy, stored.tz)
        # Degrees about world z, on the left of the stored rotation (identity here).
        expected = SE3.from_rpy_deg(0.0, 0.0, yaw)
        assert (pose.qw, pose.qx, pose.qy, pose.qz) == pytest.approx(
            (expected.qw, expected.qx, expected.qy, expected.qz), abs=1e-15
        )
        # Degrees, counter-clockwise seen from world +z: body +x turns toward world +y.
        heading = pose.translation(0.0, 0.0, 0.0).apply((1.0, 0.0, 0.0))
        assert heading == pytest.approx(
            (math.cos(math.radians(yaw)), math.sin(math.radians(yaw)), 0.0), abs=1e-12
        )


def test_a_v1_sweep_cell_keeps_its_run_id(tmp_path: Path) -> None:
    manifest = load_manifest(SWEEP_MANIFEST)
    model = select_model(manifest, None)
    grid = load_grid("pose_noise_xy: [0.5]\nlatency_frames: [1]\nseeds: [3]")
    spec = grid.cells()[0].spec
    assert spec.canonical() == "latency_frames=1,pose_noise_xy=0.5,seed=3"
    options = SweepOptions(
        manifest=manifest,
        scenes=tmp_path / "split",
        out=tmp_path / "out",
        run_id="sweep",
        grid=grid,
        evals=(default_eval(),),
    )
    payload: dict[str, object] = {
        "manifest_sha256": manifest_sha256(manifest),
        "model": model.key,
        "spec": "latency_frames=1,pose_noise_xy=0.5,seed=3",
        "scenes_root": str((tmp_path / "split").resolve()),
        "agents": None,
        "source": None,
        "scenes": None,
        "raw_root": None,
        "media_roots": [],
        "options": {},
    }
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    digest = hashlib.blake2s(text.encode("utf-8"), digest_size=5).hexdigest()
    assert run_id_for(options, model, spec) == f"sweep-{digest}"
