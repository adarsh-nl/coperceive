# SPDX-License-Identifier: Apache-2.0
"""The OpenCOOD plugin's feature capture: the reduction, the grid, finding the modules to
hook, the hooks themselves, the capture session and the worker's messages.

Most tests use the torch-free stand-ins of ``tests/fake_model_plugin/feature_fakes.py`` and
run everywhere. Three use torch itself (a real ``torch.nn.Module`` and real tensors, and the
full chain with the fake OpenCOOD); like the plugin's other torch tests they are skipped
where torch is not installed and run in CI's ``test`` jobs, which install CPU torch.
"""

from __future__ import annotations

import io
import json
import struct
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import numpy as np
import pytest
from coperceive.cli import main
from coperceive.evaluation.predictions import read_boxes, read_run_meta
from coperceive.models import capture as parent
from coperceive.models.capture import parse_frame_index, read_planes
from coperceive.store import write_scene

from tests.cooperative import cooperative_scene
from tests.fake_model_plugin import feature_fakes as fakes
from tests.opencood_plugin import (
    copy_plugin_for_tests,
    load,
    torch_weights_bytes,
    write_checkpoint,
)

features: Any = load("opencood_features")
POSE = {"qw": 1.0, "qx": 0.0, "qy": 0.0, "qz": 0.0, "tx": 20.0, "ty": 0.0, "tz": 0.0}
RAMP = np.arange(12, dtype=np.float64).reshape(3, 4)  # features_for(...) at a time of 0
BY_HAND = [
    [[[1.0, -2.0], [3.0, -4.0]], [[-3.0, 2.0], [1.0, 0.0]]],
    [[[0.0, 0.0], [8.0, 0.0]], [[0.0, 4.0], [0.0, 0.0]]],
]
# The mean over the two channels of the absolute values above, cell by cell.
BY_HAND_REDUCED = [[[2.0, 2.0], [2.0, 2.0]], [[0.0, 2.0], [4.0, 0.0]]]


# -- the reduction and the grid --------------------------------------------------------------


def test_mean_abs_on_a_tensor_worked_by_hand() -> None:
    reduced = features.reduce_channels(fakes.FakeTensor(BY_HAND))
    assert reduced.tolist() == BY_HAND_REDUCED and reduced.dtype == np.float32
    # The first family's backbone returns a mapping that holds the tensor.
    wrapped = {"spatial_features_2d": fakes.FakeTensor(BY_HAND)}
    assert features.reduce_channels(wrapped).tolist() == BY_HAND_REDUCED


def test_mean_abs_on_a_real_tensor() -> None:
    torch = pytest.importorskip("torch")
    reduced = features.reduce_channels(torch.tensor(BY_HAND, dtype=torch.float64))
    assert reduced.tolist() == BY_HAND_REDUCED and reduced.dtype == np.float32


@pytest.mark.parametrize(
    ("shape", "message"),
    [((2, 3, 4), "4-D"), ((0, 2, 3, 4), "4-D"), ((1, 1, 4097, 1), "size limit")],
)
def test_the_reduction_refuses_what_is_not_a_plane_per_agent(
    shape: tuple[int, ...], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        features.reduce_channels(fakes.FakeTensor(np.zeros(shape)))
    with pytest.raises(ValueError, match="4-D"):
        features.reduce_channels({"other_key": fakes.FakeTensor(BY_HAND)})


def _config(extent: object, args: object = None) -> dict[str, object]:
    return {"fusion": {"args": args}, "preprocess": {"cav_lidar_range": extent}}


def test_the_grid_is_the_lidar_range_in_the_schema_body_frame() -> None:
    grid = features.grid_from_config(_config([-10.0, -4.0, -3.0, 30.0, 6.0, 1.0], args=[]))
    assert grid == {
        "corner_xy_m": [-10.0, 4.0],
        "col_edge_xy_m": [40.0, 0.0],
        "row_edge_xy_m": [0.0, -10.0],
        "z_range_m": [-3.0, 1.0],
    }
    # By hand, for 5 rows and 4 columns: the first cell is 10 m by 2 m, its centre is at
    # (-5, -3) in OpenCOOD's left-handed frame, so at (-5, +3) in the schema body frame.
    corner, across, down = grid["corner_xy_m"], grid["col_edge_xy_m"], grid["row_edge_xy_m"]
    centre = [corner[i] + across[i] * 0.5 / 4 + down[i] * 0.5 / 5 for i in (0, 1)]
    assert centre == [-5.0, 3.0]


@pytest.mark.parametrize(
    ("config", "message"),
    [
        (None, "no checkpoint config"),
        (_config([-10.0, -4.0, -3.0, 30.0, 6.0]), "six-number"),
        (_config("wide"), "six-number"),
        (_config([0.0, 0.0, 0.0, float("inf"), 1.0, 1.0]), "six-number"),
        (_config([5.0, -4.0, -3.0, 5.0, 6.0, 1.0]), "empty"),
        (_config([-1.0, -1.0, 2.0, 1.0, 1.0, 1.0]), "empty"),  # z_min above z_max
        (_config([-1.0, -1.0, -1.0, 1.0, 1.0, 1.0], {"proj_first": False}), "proj_first"),
    ],
)
def test_a_config_without_a_usable_grid_makes_capture_unavailable(
    config: object, message: str
) -> None:
    with pytest.raises(features.CaptureUnavailable, match=message):
        features.grid_from_config(config)


def test_the_plugin_and_the_parent_agree_on_the_constants_of_the_format() -> None:
    """The plugin cannot import the parent (another interpreter, Python 3.7), so the writer
    and the reader each state the format's names and limits; they must be the same."""
    assert (features.FORMAT, features.FORMAT_VERSION) == (parent.FORMAT, parent.FORMAT_VERSION)
    assert features.FEATURES_DIR == parent.FEATURES_DIR
    assert features.INDEX_SUFFIX == parent.INDEX_SUFFIX
    assert features.PLANES_SUFFIX == parent.PLANES_SUFFIX
    assert features.MAX_PLANE_SIDE == parent.MAX_PLANE_SIDE
    assert features.MAX_PLANE_CELLS == parent.MAX_PLANE_CELLS
    assert features.REASON_LIMIT == parent.TEXT_LIMIT
    assert (features.REDUCTION, features.DTYPE, features.LEVELS) == ("mean_abs", "uint8", 255)


# -- finding the modules ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("model", "agent_layer", "fused_layer"),
    [
        (fakes.PointPillarCoBEVT(), "naive_compressor", "fusion_net"),
        (fakes.PointPillarCoBEVT(compress=False), "shrink_conv", "fusion_net"),
        (fakes.PointPillarCoBEVT(shrink=False, compress=False), "backbone", "fusion_net"),
        (fakes.PointPillarFCooper(shrink=False), "naive_compressor", "fusion_net"),
        (fakes.PointPillarIntermediate(), "backbone.blocks.0", "backbone.fuse_modules.0"),
        (
            fakes.PointPillarIntermediate(compress=True),
            "backbone.compression_modules.0",
            "backbone.fuse_modules.0",
        ),
    ],
)
def test_the_modules_to_hook_follow_the_model_class(
    model: Any, agent_layer: str, fused_layer: str
) -> None:
    found = features.find_modules(model)
    assert (found[0], found[2]) == (agent_layer, fused_layer)
    parts = agent_layer.split(".")
    expected = getattr(model, parts[0])
    if len(parts) == 3:
        expected = getattr(expected, parts[1])[int(parts[2])]
    assert found[1] is expected


def test_a_model_that_is_not_known_is_never_guessed_at() -> None:
    # The same attribute names as a known class are not enough: the class must be one read.
    with pytest.raises(features.CaptureUnavailable, match="UnknownModel is not a model class"):
        features.find_modules(fakes.UnknownModel())
    with pytest.raises(features.CaptureUnavailable, match="PointPillarCoBEVT, PointPillarFCooper"):
        features.find_modules(object())
    broken = fakes.PointPillarCoBEVT()
    del broken.fusion_net
    with pytest.raises(features.CaptureUnavailable, match="no backbone and fusion_net"):
        features.find_modules(broken)
    hollow = fakes.PointPillarIntermediate()
    hollow.backbone.fuse_modules = []
    with pytest.raises(features.CaptureUnavailable, match="no blocks and fuse_modules"):
        features.find_modules(hollow)
    with pytest.raises(features.CaptureUnavailable, match="early fusion"):
        features.find_modules(fakes.PointPillarCoBEVT(), "EarlyFusionDataset")


# -- the hooks -------------------------------------------------------------------------------


def _hook_counts(model: Any) -> dict[str, int]:
    names = ("backbone", "shrink_conv", "naive_compressor", "fusion_net")
    return {name: len(getattr(model, name).hooks) for name in names}


def test_hooks_are_registered_on_two_modules_and_removed() -> None:
    model = fakes.PointPillarCoBEVT()
    plain = model(fakes.features_for(2, 0))["psm"].array
    none = {"backbone": 0, "shrink_conv": 0, "naive_compressor": 0, "fusion_net": 0}
    assert _hook_counts(model) == none

    hooks = features.ModelHooks(model)
    assert _hook_counts(model) == {**none, "naive_compressor": 1, "fusion_net": 1}
    hooks.begin()
    hooked = model(fakes.features_for(2, 0))["psm"].array
    assert hooked.tolist() == plain.tolist()  # the model's own output is what it was
    # By hand: the layers multiply by 2 then 3, so agent n holds 6 (n + 1) times the ramp in
    # its first channel and minus that in its second; the mean of the absolute values is the
    # same. The fused map is the largest value over the agents: 12 x ramp and -6 x ramp,
    # whose mean absolute value is 9 x ramp.
    agents, fused = hooks.take(2)
    assert agents.tolist() == [(6 * RAMP).tolist(), (12 * RAMP).tolist()]
    assert fused.tolist() == (9 * RAMP).tolist()

    hooks.remove()
    assert _hook_counts(model) == none
    hooks.begin()
    model(fakes.features_for(2, 0))
    with pytest.raises(ValueError, match="did not run"):
        hooks.take(2)


def test_a_hook_that_cannot_use_an_output_leaves_the_forward_pass_alone() -> None:
    model = fakes.PointPillarCoBEVT()
    model.fusion_net = fakes.FakeModule(lambda tensor: fakes.FakeTensor(tensor.array[0, 0]))
    hooks = features.ModelHooks(model)
    hooks.begin()
    output = model(fakes.features_for(2, 0))["psm"]
    assert output.shape == (3, 4)  # the forward pass returned as it would without hooks
    with pytest.raises(ValueError, match="expected a 4-D feature tensor"):
        hooks.take(2)

    model = fakes.PointPillarCoBEVT()
    counted = features.ModelHooks(model)
    counted.begin()
    model(fakes.features_for(2, 0))
    with pytest.raises(ValueError, match="kept 2 of the 3 agents sent"):
        counted.take(3)


def test_hooks_on_a_real_torch_module_are_registered_and_removed() -> None:
    torch = pytest.importorskip("torch")

    class Scale(torch.nn.Module):
        factor = 1.0

        def forward(self, tensor: Any) -> Any:
            return tensor * self.factor

    class Fuse(torch.nn.Module):
        def forward(self, tensor: Any) -> Any:
            return tensor.max(dim=0, keepdim=True).values

    class PointPillarFCooper(torch.nn.Module):  # the name the plugin looks for
        def forward(self, tensor: Any) -> Any:
            layers: Any = self
            return layers.fusion_net(layers.naive_compressor(layers.backbone(tensor)))

    model: Any = PointPillarFCooper()
    model.backbone, model.naive_compressor, model.fusion_net = Scale(), Scale(), Fuse()
    model.naive_compressor.factor = 6.0
    model.eval()
    batch = torch.tensor(fakes.features_for(2, 0).array, dtype=torch.float32)
    with torch.no_grad():
        plain = model(batch)
    hooks = features.ModelHooks(model)
    registered = [len(module._forward_hooks) for module in model.children()]  # noqa: SLF001
    assert registered == [0, 1, 1]
    hooks.begin()
    with torch.no_grad():
        assert torch.equal(model(batch), plain)
    agents, fused = hooks.take(2)
    assert agents.tolist() == [(6 * RAMP).tolist(), (12 * RAMP).tolist()]
    assert fused.tolist() == (9 * RAMP).tolist()
    hooks.remove()
    assert [len(module._forward_hooks) for module in model.children()] == [0, 0, 0]  # noqa: SLF001


# -- the capture session ---------------------------------------------------------------------


def _quiet(_text: str) -> None:
    return None


def _configure(work: Path, max_bytes: int | None, scene_id: str = "coop") -> dict[str, Any]:
    message: dict[str, Any] = {"type": "configure", "scene_id": scene_id, "work_dir": str(work)}
    if max_bytes is not None:
        message["capture"] = {"features": {"max_bytes": max_bytes}}
    return message


def _one_frame(session: Any, model: Any, time_us: int, agents: list[str]) -> dict[str, Any]:
    session.begin()
    model(fakes.features_for(2, time_us))
    session.finish_frame(time_us, agents, agents[0], POSE)
    return cast(dict[str, Any], session.result_fields())


def test_a_session_writes_whole_frames_the_parent_reader_accepts(tmp_path: Path) -> None:
    logs: list[str] = []
    model = fakes.PointPillarCoBEVT()
    session = features.CaptureSession(logs.append)
    state = session.configure(_configure(tmp_path, 100_000), fakes.FakeEngine(model), "m")
    assert state == {"features": {"state": "on", "reason": ""}}
    assert any("per-agent features from naive_compressor" in line for line in logs)

    fields = _one_frame(session, model, 0, ["a", "b"])
    assert fields == {"artifacts": ["0.features.bin", "0.features.json"]}
    folder = tmp_path / "artifacts" / "m" / "features" / "coop"
    assert sorted(p.name for p in folder.iterdir()) == ["0.features.bin", "0.features.json"]
    index = parse_frame_index((folder / "0.features.json").read_bytes())
    planes = read_planes(index, (folder / "0.features.bin").read_bytes())
    assert [p.agent_id for p in index.planes] == ["a", "b", None]
    # The largest values are 6 x 11, 12 x 11 and 9 x 11, and the scale is that over 255.
    assert [p.scale for p in index.planes] == [66 / 255, 132 / 255, 99 / 255]
    for plane, info, factor in zip(planes, index.planes, (6, 12, 9), strict=True):
        assert plane.shape == (3, 4) and int(plane.max()) == 255
        assert float(np.abs(plane * info.scale - factor * RAMP).max()) <= info.scale / 2 + 1e-12
    assert index.grid == {
        "frame": "body",
        "agent_id": "a",
        "world_from_body": POSE,
        "corner_xy_m": [-8.0, 3.0],
        "col_edge_xy_m": [16.0, 0.0],
        "row_edge_xy_m": [0.0, -6.0],
        "z_range_m": [-3.0, 1.0],
    }
    assert index.model == {
        "class": "PointPillarCoBEVT",
        "agent_layer": "naive_compressor",
        "fused_layer": "fusion_net",
    }
    used = sum(path.stat().st_size for path in folder.iterdir())
    assert session.remaining == 100_000 - used
    assert session.result_fields() == {}  # a frame's fields are given once


def test_a_session_stops_at_the_budget_on_a_frame_boundary(tmp_path: Path) -> None:
    model = fakes.PointPillarCoBEVT()
    session = features.CaptureSession(_quiet)
    session.configure(_configure(tmp_path / "sizing", 100_000), fakes.FakeEngine(model), "m")
    _one_frame(session, model, 0, ["a", "b"])
    _one_frame(session, model, 100, ["a", "b"])
    sizes = [100_000 - session.remaining]
    session.close()

    model = fakes.PointPillarCoBEVT()
    session = features.CaptureSession(_quiet)
    session.configure(_configure(tmp_path, sizes[0] - 1), fakes.FakeEngine(model), "m")
    assert "artifacts" in _one_frame(session, model, 0, ["a", "b"])
    stopped = _one_frame(session, model, 100, ["a", "b"])
    assert stopped["capture"]["features"]["state"] == "budget"
    assert "the frame at 100 us needs" in stopped["capture"]["features"]["reason"]
    folder = tmp_path / "artifacts" / "m" / "features" / "coop"
    assert sorted(p.name for p in folder.iterdir()) == ["0.features.bin", "0.features.json"]
    assert _hook_counts(model)["naive_compressor"] == 0  # stopped: no hook stays on the model
    assert _one_frame(session, model, 200, ["a", "b"]) == {}  # and nothing more is said
    again = session.configure(_configure(tmp_path, 100_000, "next"), fakes.FakeEngine(model), "m")
    assert again["features"]["state"] == "budget"  # ended for the run, not per scene


def test_a_session_reports_a_model_it_cannot_capture(tmp_path: Path) -> None:
    session = features.CaptureSession(_quiet)
    engine = fakes.FakeEngine(fakes.UnknownModel())
    state = session.configure(_configure(tmp_path, 1000), engine, "m")
    assert state["features"]["state"] == "unavailable"
    assert "UnknownModel is not a model class" in state["features"]["reason"]
    assert not (tmp_path / "artifacts").exists()
    session.begin()
    session.finish_frame(0, ["a"], "a", POSE)
    assert session.result_fields() == {}

    bare = features.CaptureSession(_quiet)
    state = bare.configure(_configure(tmp_path, 1000), object(), "m")
    assert state["features"] == {
        "state": "unavailable",
        "reason": "the engine keeps no checkpoint config to read the grid from",
    }


def test_a_session_that_is_not_asked_does_nothing(tmp_path: Path) -> None:
    model = fakes.PointPillarCoBEVT()
    session = features.CaptureSession(_quiet)
    assert session.configure(_configure(tmp_path, None), fakes.FakeEngine(model), "m") is None
    assert session.state == "off" and _hook_counts(model)["fusion_net"] == 0
    assert _one_frame(session, model, 0, ["a", "b"]) == {}
    assert not (tmp_path / "artifacts").exists()

    session.configure(_configure(tmp_path, 100_000), fakes.FakeEngine(model), "m")
    assert _hook_counts(model)["fusion_net"] == 1
    # A later scene without the request takes the hooks off again; so does the end of a run.
    assert session.configure(_configure(tmp_path, None), fakes.FakeEngine(model), "m") is None
    assert _hook_counts(model)["fusion_net"] == 0
    session.configure(_configure(tmp_path, 100_000), fakes.FakeEngine(model), "m")
    session.close()
    assert _hook_counts(model)["fusion_net"] == 0


def test_a_frame_whose_rows_cannot_be_matched_to_agents_ends_capture(tmp_path: Path) -> None:
    model = fakes.PointPillarCoBEVT()
    session = features.CaptureSession(_quiet)
    session.configure(_configure(tmp_path, 100_000), fakes.FakeEngine(model), "m")
    fields = _one_frame(session, model, 0, ["a", "b", "c"])
    assert fields["capture"]["features"]["state"] == "failed"
    assert "kept 2 of the 3 agents sent" in fields["capture"]["features"]["reason"]
    assert list((tmp_path / "artifacts" / "m" / "features" / "coop").iterdir()) == []
    assert _hook_counts(model)["fusion_net"] == 0


class _BrokenPose(dict[str, float]):
    """A pose whose lookup fails in a way the capture code has no name for."""

    def __getitem__(self, key: str) -> float:
        raise RuntimeError(f"no {key} here")


def test_an_error_nobody_planned_for_ends_capture_and_never_the_frame(tmp_path: Path) -> None:
    model = fakes.PointPillarCoBEVT()
    session = features.CaptureSession(_quiet)
    session.configure(_configure(tmp_path, 100_000), fakes.FakeEngine(model), "m")
    session.begin()
    model(fakes.features_for(2, 0))
    session.finish_frame(0, ["a", "b"], "a", _BrokenPose())  # returns: the boxes still go out
    state = session.result_fields()["capture"]["features"]
    assert state == {
        "state": "failed",
        "reason": "the frame's pose or planes are not usable (no qw here)",
    }
    assert list((tmp_path / "artifacts" / "m" / "features" / "coop").iterdir()) == []
    assert _hook_counts(model)["fusion_net"] == 0


# -- the worker's messages -------------------------------------------------------------------

MODEL = "cobevt-lidar-v2xset"
# An ego vehicle, a roadside unit 10 m from it and a second vehicle 30 m from it.
POSITIONS = {"-1": 10.0, "650": 20.0, "641": 50.0}
KINDS = {"-1": "infrastructure", "650": "vehicle", "641": "vehicle"}


class _Engine(fakes.FakeEngine):
    """The engine the worker drives: one forward pass of the stand-in model per frame."""

    com_range = 70.0
    max_cav = 5

    def infer(self, base_data: dict[str, object], *, scene_id: str = "", time_us: int = 0) -> Any:
        self.model(fakes.features_for(len(base_data), time_us))
        box = {"center": [5.0, 0.0, -1.5], "size_lwh": [4.0, 2.0, 1.5], "heading": 0.0}
        return [{**box, "score": 0.9}]


def _messages(tmp_path: Path, capture: bool) -> tuple[dict[str, Any], dict[str, Any]]:
    identity = {"qw": 1.0, "qx": 0.0, "qy": 0.0, "qz": 0.0, "tx": 0.0, "ty": 0.0, "tz": 0.0}
    for key in KINDS:  # one sweep file per agent, as the parent writes them
        (tmp_path / f"{key}.bin").write_bytes(struct.pack("<4f", 0.0, 0.0, 0.0, 0.0))
    lidar = {"sensor_id": "lidar", "modality": "lidar", "body_from_sensor": identity}
    points = {"sensor_id": "lidar", "count": 1, "layout": "xyzi_f32le"}
    configure: dict[str, Any] = {
        "type": "configure",
        "protocol": 1,
        "model": MODEL,
        "scene_id": "coop",
        "agents": [{"agent_id": key, "agent_type": kind} for key, kind in KINDS.items()],
        "source": "fused",
        "options": {"checkpoint": "ck.zip"},
        "work_dir": str(tmp_path),
        "scene_dir": str(tmp_path),
        "device": "cpu",
        "sensors": [{"agent_id": key, **lidar} for key in KINDS],
        "samples": [100_000],
    }
    if capture:
        configure["capture"] = {"features": {"max_bytes": 100_000}}
    frame: dict[str, Any] = {
        "type": "frame",
        "protocol": 1,
        "id": 1,
        "scene_id": "coop",
        "time_us": 100_000,
        "poses": {key: {**identity, "tx": x} for key, x in POSITIONS.items()},
        "images": [],
        "points": [
            {"agent_id": key, "path": str(tmp_path / f"{key}.bin"), **points} for key in KINDS
        ],
    }
    return configure, frame


def _worker(monkeypatch: pytest.MonkeyPatch) -> tuple[Any, _Engine, list[dict[str, Any]]]:
    worker_module = load("worker")
    emitted: list[dict[str, Any]] = []
    monkeypatch.setattr(worker_module, "_emit", emitted.append)
    worker = worker_module.Worker(MODEL, "")
    engine = _Engine(fakes.PointPillarCoBEVT())
    worker.engine = engine
    return worker, engine, emitted


def test_the_worker_adds_nothing_to_its_messages_unless_asked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    worker, engine, emitted = _worker(monkeypatch)
    configure, frame = _messages(tmp_path, capture=False)
    worker._configure(configure)  # noqa: SLF001 - the worker's own protocol step
    worker._frame(frame)  # noqa: SLF001
    configured, result = emitted
    keys = ["type", "scene_id", "eval_noise", "trained_with_noise", "loaded_model"]
    assert list(configured) == keys  # no capture key
    assert list(result) == ["type", "id", "boxes"] and len(result["boxes"]) == 1
    assert _hook_counts(engine.model) == dict.fromkeys(_hook_counts(engine.model), 0)
    assert not (tmp_path / "artifacts").exists()


def test_the_worker_reports_the_files_of_a_captured_frame_in_agent_order(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    worker, engine, emitted = _worker(monkeypatch)
    configure, frame = _messages(tmp_path, capture=True)
    lines = "".join(json.dumps(message) + "\n" for message in (configure, frame, {"type": "bye"}))
    monkeypatch.setattr(sys, "stdin", io.StringIO(lines))
    assert worker.run() == 0
    _, configured, result = emitted
    assert configured["capture"] == {"features": {"state": "on", "reason": ""}}
    assert result["artifacts"] == ["100000.features.bin", "100000.features.json"]
    assert "capture" not in result and len(result["boxes"]) == 1
    folder = tmp_path / "artifacts" / MODEL / "features" / "coop"
    index = parse_frame_index((folder / "100000.features.json").read_bytes())
    # The ego first, then the others by distance: the roadside unit is nearer than the vehicle.
    assert [p.agent_id for p in index.planes] == ["650", "-1", "641", None]
    assert index.grid["agent_id"] == "650"
    assert index.grid["world_from_body"] == frame["poses"]["650"]
    read_planes(index, (folder / "100000.features.bin").read_bytes())
    # The run ended (bye): no hook is left on the user's model.
    assert _hook_counts(engine.model) == dict.fromkeys(_hook_counts(engine.model), 0)


@pytest.mark.parametrize("ending", ["end of input", "error"])
def test_the_worker_leaves_no_hook_when_its_loop_ends_without_bye(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, ending: str
) -> None:
    worker, engine, emitted = _worker(monkeypatch)
    configure, frame = _messages(tmp_path, capture=True)
    lines = "".join(json.dumps(message) + "\n" for message in (configure, frame))
    monkeypatch.setattr(sys, "stdin", io.StringIO(lines))  # no bye: the input just ends
    if ending == "error":

        def broken(_message: dict[str, Any]) -> None:
            assert _hook_counts(engine.model)["fusion_net"] == 1  # the hooks are on here
            raise RuntimeError("the frame step broke")

        monkeypatch.setattr(worker, "_frame", broken)
        with pytest.raises(RuntimeError, match="the frame step broke"):
            worker.run()
    else:
        assert worker.run() == 0
        assert emitted[-1]["artifacts"] == ["100000.features.bin", "100000.features.json"]
    assert emitted[1]["capture"] == {"features": {"state": "on", "reason": ""}}
    assert _hook_counts(engine.model) == dict.fromkeys(_hook_counts(engine.model), 0)


def test_the_real_chain_says_when_a_model_cannot_be_captured(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The fake OpenCOOD's model is not a class the plugin knows: the run still completes with
    the same box, and run.json and the command's output say why there are no features."""
    pytest.importorskip("torch")
    manifest = copy_plugin_for_tests(tmp_path)
    checkpoint = write_checkpoint(tmp_path / "cobevt_lidar.zip", weights=torch_weights_bytes())
    scenes, predictions = tmp_path / "scenes", tmp_path / "predictions"
    write_scene(replace(cooperative_scene(), scene_id="coop"), scenes / "coop")
    main(
        [
            *("model", "run", "--manifest", str(manifest), "--scenes", str(scenes)),
            *("--out", str(predictions), "--run-id", "r1", "--model", MODEL),
            *("--option", f"checkpoint={checkpoint}", "--capture-features"),
        ]
    )
    assert len(read_boxes(predictions, "r1", "coop")) == 1
    provenance = read_run_meta(predictions, "r1").provenance
    assert provenance is not None and provenance["status"] == "complete"
    block = cast(dict[str, Any], provenance["feature_capture"])
    assert block["status"] == "unavailable" and block["frames"] == 0
    assert "FakeModel is not a model class" in block["reason"]
    entry = block["scenes"]["coop"]  # the scene is listed, without features, with the reason
    assert (entry["status"], entry["reason"], entry["index"]) == (
        "unavailable",
        block["reason"],
        None,
    )
    assert "feature capture not available for this model: FakeModel" in capsys.readouterr().out
    assert not (predictions / "r1" / "coop" / "features").exists()
