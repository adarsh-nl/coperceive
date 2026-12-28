# SPDX-License-Identifier: Apache-2.0
"""Transmitted features: the record that is counted, the bit width, where a model's agents
transmit, the worker's messages, and the parent's ``transmitted.json``.

Most tests use the torch-free stand-ins of ``tests/fake_model_plugin/feature_fakes.py``. The
ones that use torch are skipped where it is not installed and run in CI's ``test`` jobs. The
runs with a child use ``tests/fake_model_plugin/feature_worker.py``, which drives the OpenCOOD
plugin's own session over the same stand-in model.
"""

from __future__ import annotations

import hashlib
import json
import os
import struct
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import numpy as np
import pytest
from coperceive.cli import main
from coperceive.evaluation.predictions import read_run_meta
from coperceive.models.batch import BatchError, BatchReport, RunOptions, run_batch
from coperceive.models.protocol import Result, decode, encode
from coperceive.models.spec import ModelSpecError, check_options, load_manifest
from coperceive.models.transmitted import (
    BITS,
    FrameSizes,
    SceneSizes,
    TransmittedError,
    TransmittedStore,
    parse_sizes,
    scene_sizes,
)
from coperceive.store import write_scene

from tests.cooperative import cooperative_scene
from tests.fake_model_plugin import MANIFEST as PLAIN
from tests.fake_model_plugin import feature_fakes as fakes
from tests.opencood_plugin import (
    MANIFEST,
    copy_plugin_for_tests,
    load,
    torch_weights_bytes,
    write_checkpoint,
)

features: Any = load("opencood_features")
transmit: Any = load("opencood_transmit")
TRANSMIT = PLAIN.with_name("transmit-model.yaml")
RAMP = np.arange(12, dtype=np.float64).reshape(3, 4)  # features_for(...) at a time of 0
HEADER_BYTES = 32
# 12 values (one channel, 3 x 4) at each bit width, plus the header.
BYTES_OF_12 = {32: 32 + 48, 16: 32 + 24, 8: 32 + 12, 4: 32 + 6, 2: 32 + 3}


def _quiet(_text: str) -> None:
    return None


# -- the record --------------------------------------------------------------------------------


def test_a_record_worked_by_hand() -> None:
    # Values 0, 1, 2, 3 and 6 at 2 bits: step (6 - 0) / 3 = 2, codes 0, 0.5 -> 0 (half to
    # even), 1, 1.5 -> 2, 3. Lowest code first: 0 + 0*4 + 1*16 + 2*64 = 144, then 3.
    record = transmit.encode(np.array([[[0.0, 1.0, 2.0, 3.0, 6.0]]]), 2)
    assert record == struct.pack("<4I2d", 1, 1, 5, 2, 0.0, 2.0) + bytes([144, 3])
    assert transmit.decode(record).tolist() == [[[0.0, 0.0, 2.0, 4.0, 6.0]]]
    # Four bits, two codes a byte: step 15 / 15 = 1, offset -5.
    record = transmit.encode(np.array([[[-5.0, 10.0, -4.0]]]), 4)
    assert record == struct.pack("<4I2d", 1, 1, 3, 4, -5.0, 1.0) + bytes([0 + 15 * 16, 1])
    assert transmit.decode(record).tolist() == [[[-5.0, 10.0, -4.0]]]
    record = transmit.encode(np.array([[[0.0, 65535.0, 258.0]]]), 16)
    assert record[HEADER_BYTES:] == bytes([0, 0, 255, 255, 2, 1])
    record = transmit.encode(np.array([[[1.5, -2.0]]]), 32)
    assert record == struct.pack("<4I2d2f", 1, 1, 2, 32, 0.0, 0.0, 1.5, -2.0)


@pytest.mark.parametrize("bits", BITS)
def test_the_length_and_the_error_of_a_record(bits: int) -> None:
    values = np.random.default_rng(7).normal(0.3, 4.0, size=(5, 7, 3)).astype(np.float32)
    record = transmit.encode(values, bits)
    assert len(record) == HEADER_BYTES + -(-105 * bits // 8)  # 105 values, rounded up to bytes
    restored = transmit.decode(record)
    assert restored.shape == values.shape and restored.dtype == np.float32
    if bits == 32:
        assert restored.tobytes() == values.tobytes()
        return
    step = (float(values.max()) - float(values.min())) / (2**bits - 1)
    assert float(np.abs(restored.astype(np.float64) - values).max()) <= step / 2 + 1e-6
    # The two ends of the range are kept, so a second pass finds the same codes.
    assert transmit.encode(restored, bits)[HEADER_BYTES:] == record[HEADER_BYTES:]


def test_a_constant_tensor_and_values_that_are_not_finite() -> None:
    record = transmit.encode(np.full((1, 2, 2), 3.25), 4)
    assert transmit.decode(record).tolist() == [[[3.25, 3.25], [3.25, 3.25]]]
    odd = np.array([[[1.0, float("nan"), float("inf")]]], dtype=np.float32)
    assert transmit.decode(transmit.encode(odd, 32)).tobytes() == odd.tobytes()
    with pytest.raises(ValueError, match="not finite, which 8-bit codes"):
        transmit.encode(odd, 8)
    with pytest.raises(ValueError, match="channels, rows, cols"):
        transmit.encode(np.zeros((2, 2)), 8)


# -- where a model's agents transmit -----------------------------------------------------------


@pytest.mark.parametrize(
    ("model", "layers"),
    [
        (fakes.PointPillarCoBEVT(), ["naive_compressor.encoder"]),
        (fakes.PointPillarFCooper(compress=False), ["shrink_conv"]),
        (fakes.PointPillarCoBEVT(shrink=False, compress=False), ["backbone"]),
        (fakes.PointPillarIntermediate(), ["backbone.blocks.0", "backbone.blocks.1"]),
        (
            fakes.PointPillarIntermediate(compress=True),
            ["backbone.compression_modules.0.encoder.1", "backbone.blocks.1"],
        ),
    ],
)
def test_the_transmission_points_follow_the_model_class(model: Any, layers: list[str]) -> None:
    assert [point.layer for point in transmit.transmission_points(model)] == layers


def test_a_model_without_a_known_transmission_point_is_refused_by_name() -> None:
    refused = transmit.TransmitUnavailable
    with pytest.raises(refused, match="UnknownModel is not a model class whose transmission"):
        transmit.transmission_points(fakes.UnknownModel())
    with pytest.raises(refused, match="PointPillarCoBEVT fuses early: its agents send raw points"):
        transmit.transmission_points(fakes.PointPillarCoBEVT(), "EarlyFusionDataset")
    model = fakes.PointPillarCoBEVT()
    model.naive_compressor.encoder = None
    with pytest.raises(refused, match="compressor has no encoder"):
        transmit.transmission_points(model)
    hollow = fakes.PointPillarIntermediate(compress=True)
    hollow.backbone.compression_modules[0].encoder = []
    with pytest.raises(refused, match=r"compression_modules\.0\.encoder has no stages"):
        transmit.transmission_points(hollow)
    hollow.backbone.fuse_modules = []
    with pytest.raises(refused, match="no blocks and fuse_modules"):
        transmit.transmission_points(hollow)

    session = transmit.TransmitSession(_quiet)
    with pytest.raises(refused, match="transmit_bits=8: UnknownModel .* without the option"):
        session.configure(8, fakes.FakeEngine(fakes.UnknownModel()))
    for wrong in (3, "8", True, 8.0):
        with pytest.raises(refused, match="expected one of 0, 32, 16, 8, 4, 2"):
            session.configure(wrong, fakes.FakeEngine(fakes.PointPillarCoBEVT()))


# -- the hooks ---------------------------------------------------------------------------------


def _session(model: Any, bits: int) -> Any:
    session = transmit.TransmitSession(_quiet)
    session.configure(bits, fakes.FakeEngine(model))
    session.begin()
    return session


def _sent(session: Any, agents: list[str]) -> dict[str, Any]:
    session.finish_frame(agents)
    return cast(dict[str, Any], session.result_fields()["transmitted"])


@pytest.mark.parametrize("bits", BITS)
def test_the_sizes_of_a_frame_are_the_lengths_of_what_was_written(
    monkeypatch: pytest.MonkeyPatch, bits: int
) -> None:
    written: list[bytes] = []
    real = transmit.encode

    def recorded(tensor: Any, width: int) -> bytes:
        written.append(real(tensor, width))
        return written[-1]

    monkeypatch.setattr(transmit, "encode", recorded)
    model = fakes.PointPillarCoBEVT()
    session = _session(model, bits)
    model(fakes.features_for(3, 0))
    sent = _sent(session, ["ego", "b", "c"])
    # The compressor's encoder keeps one of the two channels: 12 values an agent, and the ego
    # writes nothing.
    assert [len(record) for record in written] == [BYTES_OF_12[bits]] * 2
    assert sent == {
        "bits": bits,
        "layers": ["naive_compressor.encoder"],
        "receiver": "ego",
        "agents": {"b": BYTES_OF_12[bits], "c": BYTES_OF_12[bits]},
    }
    assert session.result_fields() == {}  # a frame's fields are given once


def test_thirty_two_bits_measure_and_change_nothing() -> None:
    for make in (fakes.PointPillarCoBEVT, fakes.PointPillarIntermediate):
        plain = make()(fakes.features_for(3, 0))
        model = make()
        session = _session(model, 32)
        measured = model(fakes.features_for(3, 0))
        assert _sent(session, ["a", "b", "c"])["agents"]
        assert {key: value.array.tolist() for key, value in measured.items()} == {
            key: value.array.tolist() for key, value in plain.items()
        }


@pytest.mark.parametrize("compress", [True, False])
def test_two_bits_change_what_the_others_send_and_never_the_ego(compress: bool) -> None:
    model = fakes.PointPillarCoBEVT(compress=compress)
    received: list[Any] = []
    fuse = model.fusion_net.function

    def fuse_and_keep(tensor: Any) -> Any:
        received.append(tensor.array.copy())
        return fuse(tensor)

    model.fusion_net.function = fuse_and_keep
    session = _session(model, 2)
    model(fakes.features_for(2, 0))
    ego, other = received[0]
    factor = 6.0 if compress else 2.0
    assert ego[0].tolist() == (factor * RAMP).tolist()  # as it is without the option
    # By hand: the other agent's first channel is 2 * factor * (0..11). Compressed, only that
    # channel is sent: 0 to 132 in 3 steps of 44, codes round(12k / 44).
    if compress:
        codes = np.array([[0, 0, 1, 1], [1, 1, 2, 2], [2, 2, 3, 3]])
        assert other[0].tolist() == (codes * 44.0).tolist()
        assert other[1].tolist() == (-other[0]).tolist()  # the decoder ran on what was received
    else:
        # Both channels in one record, from -44 to 44: step 88 / 3.
        levels = {round(value, 4) for value in other.ravel().tolist()}
        assert levels == {-44.0, -14.6667, 14.6667, 44.0}
    assert _sent(session, ["a", "b"])["agents"] == {"b": 35 if compress else 32 + 6}


def test_a_scale_that_is_sent_is_not_what_the_next_scale_starts_from() -> None:
    """An agent computes its own second scale from its features, not from what it sent."""
    model = fakes.PointPillarIntermediate()
    entered: list[Any] = []
    fused: list[Any] = []
    second, first_fusion = model.backbone.blocks[1], model.backbone.fuse_modules[0]
    second.register_forward_hook(lambda _m, inputs, _o: entered.append(inputs[0].array.copy()))
    session = _session(model, 2)
    first_fusion.register_forward_hook(lambda _m, inputs, _o: fused.append(inputs[0].array.copy()))
    model(fakes.features_for(2, 0))
    unquantised = 2.0 * fakes.features_for(2, 0).array
    assert entered[0].tolist() == unquantised.tolist()
    assert fused[0][0].tolist() == unquantised[0].tolist()  # the ego
    assert fused[0][1].tolist() != unquantised[1].tolist()  # what the other agent sent
    # Two scales of 24 values at 2 bits: 2 x (32 + 6).
    assert _sent(session, ["a", "b"])["agents"] == {"b": 76}


def test_an_ego_that_is_alone_receives_nothing() -> None:
    model = fakes.PointPillarCoBEVT()
    session = _session(model, 8)
    model(fakes.features_for(1, 0))
    assert _sent(session, ["ego"])["agents"] == {}


def test_a_frame_that_cannot_be_measured_is_an_error_and_never_a_zero() -> None:
    model = fakes.PointPillarCoBEVT()
    session = _session(model, 8)
    with pytest.raises(ValueError, match="naive_compressor.encoder did not run"):
        session.finish_frame(["a", "b"])
    model(fakes.features_for(2, 0))
    with pytest.raises(ValueError, match="kept 2 of the 3 agents sent"):
        session.finish_frame(["a", "b", "c"])
    with pytest.raises(ValueError, match="share one sweep file"):
        session.finish_frame([])
    assert session.result_fields() == {}
    with pytest.raises(ValueError, match="more than once"):
        model(fakes.features_for(2, 0))


def _registered(model: Any) -> int:
    parts = (model.backbone, model.naive_compressor, model.naive_compressor.encoder)
    return sum(len(part.hooks) + len(part.pre_hooks) for part in (*parts, model.fusion_net))


def test_the_option_off_registers_nothing_and_close_removes_the_hooks() -> None:
    model = fakes.PointPillarCoBEVT()
    session = _session(model, 0)
    assert _registered(model) == 0
    model(fakes.features_for(2, 0))
    session.finish_frame(["a", "b"])
    assert session.result_fields() == {}
    session.configure(8, fakes.FakeEngine(model))
    session.configure(8, fakes.FakeEngine(model))  # a second scene adds no second hook
    assert _registered(model) == 1
    session.close()
    assert _registered(model) == 0


def test_the_hooks_on_real_torch_modules() -> None:
    torch = pytest.importorskip("torch")

    class Backbone(torch.nn.Module):
        def forward(self, tensor: Any) -> Any:
            return {"spatial_features_2d": tensor, "record_len": 2}

    class Fuse(torch.nn.Module):
        def forward(self, tensor: Any, _record_len: Any) -> Any:
            self.received = tensor.clone()
            return tensor.max(dim=0, keepdim=True).values

    class PointPillarFCooper(torch.nn.Module):  # the name the plugin looks for
        def forward(self, tensor: Any) -> Any:
            layers: Any = self
            return layers.fusion_net(layers.backbone(tensor)["spatial_features_2d"], 2)

    class AttBackbone(torch.nn.Module):
        def forward(self, tensor: Any) -> Any:
            layers: Any = self
            first = layers.blocks[0](tensor)
            fused = layers.fuse_modules[0](first, 2)
            return fused, layers.fuse_modules[1](layers.blocks[1](first), 2)

    class PointPillarIntermediate(torch.nn.Module):
        def forward(self, tensor: Any) -> Any:
            layers: Any = self
            return layers.backbone(tensor)

    single: Any = PointPillarFCooper()
    single.backbone, single.fusion_net = Backbone(), Fuse()
    double: Any = PointPillarIntermediate()
    double.backbone = AttBackbone()
    double.backbone.blocks = torch.nn.ModuleList([torch.nn.Identity(), torch.nn.Identity()])
    double.backbone.fuse_modules = torch.nn.ModuleList([Fuse(), Fuse()])
    batch = torch.tensor(fakes.features_for(2, 0).array, dtype=torch.float32)
    for model, fusion, expected in (
        (single, single.fusion_net, 38),
        (double, double.backbone.fuse_modules[1], 76),
    ):
        for bits in (32, 2):
            session = _session(model, bits)
            with torch.no_grad():
                model(batch)
            sent = _sent(session, ["a", "b"])["agents"]["b"]
            received = fusion.received
            assert received.dtype == torch.float32
            assert torch.equal(received[0], batch[0])
            if bits == 32:
                assert torch.equal(received, batch)
            else:
                assert sent == expected
                record = transmit.encode(batch[1].numpy(), 2)
                assert received[1].numpy().tolist() == transmit.decode(record).tolist()
                assert not torch.equal(received[1], batch[1])
            session.close()


# -- the worker's messages ---------------------------------------------------------------------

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


def _answers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, model: Any, options: dict[str, Any]
) -> list[dict[str, Any]]:
    """What the real worker answers to one configure and one frame, over ``model``."""
    worker_module = load("worker")
    emitted: list[dict[str, Any]] = []
    monkeypatch.setattr(worker_module, "_emit", emitted.append)
    worker = worker_module.Worker(MODEL, "")
    worker.engine = _Engine(model)
    identity = {"qw": 1.0, "qx": 0.0, "qy": 0.0, "qz": 0.0, "tx": 0.0, "ty": 0.0, "tz": 0.0}
    for key in KINDS:  # one sweep file per agent, as the parent writes them
        (tmp_path / f"{key}.bin").write_bytes(struct.pack("<4f", 0.0, 0.0, 0.0, 0.0))
    lidar = {"sensor_id": "lidar", "modality": "lidar", "body_from_sensor": identity}
    points = {"sensor_id": "lidar", "count": 1, "layout": "xyzi_f32le"}
    worker._configure(  # noqa: SLF001 - the worker's own protocol step
        {
            "model": MODEL,
            "scene_id": "coop",
            "agents": [{"agent_id": key, "agent_type": kind} for key, kind in KINDS.items()],
            "source": "fused",
            "options": {"checkpoint": "ck.zip", **options},
            "work_dir": str(tmp_path),
            "sensors": [{"agent_id": key, **lidar} for key in KINDS],
        }
    )
    worker._frame(  # noqa: SLF001
        {
            "id": 1,
            "time_us": 100_000,
            "poses": {key: {**identity, "tx": x} for key, x in POSITIONS.items()},
            "points": [
                {"agent_id": key, "path": str(tmp_path / f"{key}.bin"), **points} for key in KINDS
            ],
        }
    )
    return emitted


def test_the_worker_reports_the_sizes_by_agent_only_with_the_option(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for options in ({}, {"transmit_bits": 0}):
        answers = _answers(monkeypatch, tmp_path, fakes.PointPillarCoBEVT(), options)
        assert list(answers[1]) == ["type", "id", "boxes"]
    _, result = _answers(monkeypatch, tmp_path, fakes.PointPillarCoBEVT(), {"transmit_bits": 8})
    assert len(result["boxes"]) == 1
    # The ego receives; the others are in sending order, the nearer roadside unit first.
    assert result["transmitted"] == {
        "bits": 8,
        "layers": ["naive_compressor.encoder"],
        "receiver": "650",
        "agents": {"-1": 44, "641": 44},
    }
    assert list(result["transmitted"]["agents"]) == ["-1", "641"]


def test_the_worker_refuses_the_option_for_a_model_it_does_not_know(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    refused, frame = _answers(monkeypatch, tmp_path, fakes.UnknownModel(), {"transmit_bits": 4})
    assert (refused["type"], refused["code"]) == ("error", "unsupported")
    assert "option transmit_bits=4: UnknownModel is not a model class" in refused["message"]
    assert "Run this model without the option" in refused["message"]
    assert (frame["type"], frame["code"]) == ("error", "frame_failed")


def test_a_captured_map_shows_what_the_fusion_received() -> None:
    model = fakes.PointPillarCoBEVT()
    session = _session(model, 2)
    hooks = features.ModelHooks(model)
    hooks.begin()
    model(fakes.features_for(2, 0))
    agents, _ = hooks.take(2)
    assert agents[0].tolist() == (6 * RAMP).tolist()
    assert len(set(agents[1].ravel().tolist())) == 4  # the four levels two bits can carry
    session.close()


def test_every_registered_model_has_the_option_off_by_default() -> None:
    for key, spec in load_manifest(MANIFEST).models.items():
        option = spec.options["transmit_bits"]
        assert (option.type, option.default) == ("int", 0), key
        assert option.choices == (0, *BITS) == (transmit.OFF, *transmit.BITS), key
        assert check_options(spec, {"transmit_bits": "8"})["transmit_bits"] == 8
        with pytest.raises(ModelSpecError, match="expected one of 0, 32, 16, 8, 4, 2"):
            check_options(spec, {"transmit_bits": "3"})


# -- the parent --------------------------------------------------------------------------------

SENT: dict[str, Any] = {"bits": 8, "layers": ["enc"], "receiver": "a", "agents": {"b": 44}}


def _result(transmitted: dict[str, Any] | None) -> Result:
    return Result(id=1, boxes=(), artifacts=(), transmitted=transmitted)


def test_the_result_key_round_trips_and_is_absent_without_sizes() -> None:
    line = encode(_result(SENT))
    assert decode(line) == _result(SENT)
    assert b"transmitted" not in encode(_result(None))


def test_scene_sizes_and_the_file_round_trip() -> None:
    alone: dict[str, Any] = {**SENT, "agents": {}}
    results = [(0, _result(SENT)), (50, _result(None)), (100, _result(alone))]
    sizes = scene_sizes("s", results, ["a", "b"])
    # The frame at 50 was not measured: it is absent, not zero. At 100 the receiver was alone.
    assert sizes == SceneSizes(
        "s", 8, ("enc",), (FrameSizes(0, "a", {"b": 44}), FrameSizes(100, "a", {}))
    )
    assert sizes is not None and sizes.total_bytes == 44
    assert parse_sizes(json.dumps(sizes.as_json()).encode("utf-8")) == sizes
    assert scene_sizes("s", [(0, _result(None))], ["a", "b"]) is None


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"agents": {"b": 0}}, "above 0"),
        ({"agents": {"b": 4.5}}, "above 0"),
        ({"agents": {"b": True}}, "above 0"),
        ({"agents": {"c": 4}}, "'c' is not an agent of this run"),
        ({"agents": {"a": 4}}, "the receiver 'a', which transmits nothing"),
        ({"agents": [4]}, "agents must be an object"),
        ({"receiver": "c"}, "'c' is not an agent of this run"),
        ({"receiver": ""}, "receiver must be a non-empty string"),
        ({"bits": 3}, "bits must be one of 32, 16, 8, 4, 2"),
        ({"layers": []}, "layers must list 1 to 64"),
        ({"layers": ["enc", "enc"]}, "different names"),
        ({"layers": ["a\nb"]}, "printable text"),
        ({"more": 1}, "exactly the keys"),
    ],
)
def test_sizes_that_do_not_follow_the_format_are_refused(
    change: dict[str, Any], message: str
) -> None:
    with pytest.raises(TransmittedError, match=message) as caught:
        scene_sizes("s", [(7, _result({**SENT, **change}))], ["a", "b"])
    assert str(caught.value).startswith("result.transmitted of the frame at 7 us: ")


def test_a_file_that_does_not_follow_the_format_is_refused() -> None:
    sizes = scene_sizes("s", [(0, _result(SENT)), (5, _result(SENT))], ["a", "b"])
    assert sizes is not None
    good = sizes.as_json()
    frames = cast(list[object], good["frames"])
    changes: list[dict[str, object]] = [
        {"format": "other"},
        {"format_version": True},
        {"frames": []},
        {"frames": frames[::-1]},
        {"scene_id": ""},
        {"extra": 1},
    ]
    for change in changes:
        with pytest.raises(TransmittedError):
            parse_sizes(json.dumps({**good, **change}).encode("utf-8"))
    with pytest.raises(TransmittedError, match="not JSON"):
        parse_sizes(b"\xff")


# -- paths: nothing is removed, written or listed through a link ---------------------------------


def _sizes(scene_id: str, size: int = 44) -> SceneSizes:
    return SceneSizes(scene_id, 8, ("enc",), (FrameSizes(0, "a", {"b": size}),))


def _linked_run(tmp_path: Path) -> tuple[Path, dict[str, Path], dict[str, dict[str, object]]]:
    """A run folder where the scene ``out`` is a link to a folder outside it and ``twin`` one
    to the scene ``real``; both targets hold a sizes file. Returns the run folder, the two
    files, and the entries ``run.json`` would hold for them if they were the scenes' own."""
    run_dir = tmp_path / "runs" / "r1"
    run_dir.mkdir(parents=True)
    folders = {"out": tmp_path / "outside", "twin": run_dir / "real"}
    files: dict[str, Path] = {}
    entries: dict[str, dict[str, object]] = {}
    for scene_id, folder in folders.items():
        # Written by the store itself, as the scene the link pretends to be.
        maker = TransmittedStore(tmp_path / "made", None)
        assert maker.put(_sizes(scene_id))
        folder.mkdir(parents=True)
        files[scene_id] = folder / "transmitted.json"
        made = tmp_path / "made" / scene_id / "transmitted.json"
        files[scene_id].write_bytes(made.read_bytes())
        provenance = maker.provenance()
        assert provenance is not None
        entries[scene_id] = cast("dict[str, dict[str, object]]", provenance["scenes"])[scene_id]
        (run_dir / scene_id).symlink_to(folder, target_is_directory=True)
    return run_dir, files, entries


@pytest.mark.parametrize("scene_id", ["out", "twin"])
def test_forgetting_a_scene_never_removes_through_a_scene_folder_that_is_a_link(
    tmp_path: Path, scene_id: str
) -> None:
    run_dir, files, _ = _linked_run(tmp_path)
    before = files[scene_id].read_bytes()
    TransmittedStore(run_dir, None).forget(scene_id)
    assert files[scene_id].read_bytes() == before
    assert (run_dir / scene_id).is_symlink()


@pytest.mark.parametrize("scene_id", ["out", "twin"])
def test_the_sizes_are_not_written_through_a_scene_folder_that_is_a_link(
    tmp_path: Path, scene_id: str
) -> None:
    run_dir, files, _ = _linked_run(tmp_path)
    before = files[scene_id].read_bytes()
    store = TransmittedStore(run_dir, None)
    with pytest.raises(TransmittedError, match=f"scene '{scene_id}' .* is a link") as caught:
        store.put(_sizes(scene_id, 99))
    assert str(tmp_path) not in str(caught.value)  # the reason goes to run.json: no local path
    assert [path.name for path in files[scene_id].parent.iterdir()] == ["transmitted.json"]
    assert files[scene_id].read_bytes() == before
    assert store.provenance() is None


@pytest.mark.parametrize("scene_id", ["../x", "/x", "..", ""])
def test_a_scene_id_that_is_not_a_folder_name_is_not_written(tmp_path: Path, scene_id: str) -> None:
    run_dir = tmp_path / "runs" / "r1"
    with pytest.raises(TransmittedError, match="is not a directory name"):
        TransmittedStore(run_dir, None).put(_sizes(scene_id))
    assert list(tmp_path.iterdir()) == []


def test_a_link_in_place_of_the_file_is_replaced_and_its_target_kept(tmp_path: Path) -> None:
    run_dir, kept = tmp_path / "r1", tmp_path / "kept.txt"
    kept.write_text("kept", encoding="utf-8")
    (run_dir / "s").mkdir(parents=True)
    for name in ("transmitted.json", "transmitted.json.part"):
        (run_dir / "s" / name).symlink_to(kept)
    assert TransmittedStore(run_dir, None).put(_sizes("s"))
    assert kept.read_text(encoding="utf-8") == "kept"
    (written,) = (run_dir / "s").iterdir()
    assert not written.is_symlink() and parse_sizes(written.read_bytes()) == _sizes("s")


def test_a_recorded_scene_outside_the_run_folder_is_not_listed(tmp_path: Path) -> None:
    run_dir, files, entries = _linked_run(tmp_path)
    own = TransmittedStore(run_dir, None)
    assert own.put(_sizes("own"))
    provenance = own.provenance()
    assert provenance is not None
    scenes = cast("dict[str, dict[str, object]]", provenance["scenes"])
    # A scene id that climbs out of the run folder, to a file that is there and is as recorded.
    (tmp_path / "runs" / "x").mkdir()
    climbing = (json.dumps(_sizes("../x").as_json(), indent=1) + "\n").encode("utf-8")
    (tmp_path / "runs" / "x" / "transmitted.json").write_bytes(climbing)
    entries["../x"] = {
        **scenes["own"],
        "file": "../x/transmitted.json",
        "sha256": hashlib.sha256(climbing).hexdigest(),
    }
    stored = {"transmitted_features": {**provenance, "scenes": {**entries, **scenes}}}
    # Only the run's own scene stays; every entry left out matches the file it names.
    assert TransmittedStore(run_dir, stored).provenance() == provenance
    for scene_id, path in files.items():
        assert entries[scene_id]["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()


# -- a run with a child ------------------------------------------------------------------------


@pytest.fixture
def roots(tmp_path: Path) -> tuple[Path, Path]:
    for name in ("coop", "other"):
        write_scene(replace(cooperative_scene(), scene_id=name), tmp_path / "scenes" / name)
    return tmp_path / "scenes", tmp_path / "predictions"


def _run(roots: tuple[Path, Path], run_id: str, scenes: str = "coop", **kwargs: Any) -> BatchReport:
    options = {key: str(kwargs.pop(key)) for key in ("transmit_bits", "misbehave") if key in kwargs}
    return run_batch(
        load_manifest(TRANSMIT),
        roots[0],
        roots[1],
        run_id,
        RunOptions(scene_ids=(scenes,), options=options, **kwargs),
        created_utc="2026-10-18T12:00:00Z",
        parent_env={"PATH": os.environ.get("PATH", "/usr/bin"), "HOME": str(roots[1])},
    )


def _provenance(out: Path, run_id: str) -> dict[str, Any]:
    provenance = read_run_meta(out, run_id).provenance
    assert provenance is not None
    return dict(provenance)


def test_a_run_writes_one_sizes_file_per_scene_and_lists_it(roots: tuple[Path, Path]) -> None:
    _, out = roots
    report = _run(roots, "r1", transmit_bits=8)
    assert report.status == "complete"
    data = (out / "r1" / "coop" / "transmitted.json").read_bytes()
    sizes = parse_sizes(data)
    # The scene's agents by time: at 0 the vehicle and the mast, at 100 and 200 ms the vehicle
    # and the uav, at every other time one agent, which receives nothing.
    pair, alone = 44, 0
    assert [(f.time_us, f.receiver, f.total_bytes) for f in sizes.frames] == [
        (0, "vehicle", pair),
        (50_000, "uav", alone),
        (100_000, "vehicle", pair),
        (160_000, "uav", alone),
        (200_000, "vehicle", pair),
        (300_000, "vehicle", alone),
        (400_000, "mast", alone),
    ]
    assert dict(sizes.frames[0].agents) == {"mast": 44}
    entry = {
        "file": "coop/transmitted.json",
        "sha256": hashlib.sha256(data).hexdigest(),
        "bits": 8,
        "frames": 7,
        "transmitted_bytes": 132,
    }
    provenance = _provenance(out, "r1")
    assert provenance["transmitted_features"] == {
        "format": "coperceive-transmitted",
        "format_version": 1,
        "scenes": {"coop": entry},
    }
    assert provenance["options"]["transmit_bits"] == 8
    assert report.transmitted == (
        "transmitted features: 132 bytes in 7 frames (19 a frame) at 8 bits a value"
    )

    # Another scene under the same run id, with another width, needs --force: run.json holds one
    # set of options. Then both stay listed as they are, and the earlier scene is named.
    with pytest.raises(BatchError, match="transmit_bits=8.*transmit_bits=2"):
        _run(roots, "r1", "other", transmit_bits=2)
    assert not (out / "r1" / "other").exists()
    _run(roots, "r1", "other", transmit_bits=2, force=True)
    assert _provenance(out, "r1")["scenes_with_other_settings"] == ["coop"]
    scenes = _provenance(out, "r1")["transmitted_features"]["scenes"]
    assert scenes["coop"] == entry and scenes["other"]["bits"] == 2
    # A file that is no longer the recorded one is dropped from the listing.
    (out / "r1" / "coop" / "transmitted.json").write_bytes(data + b" ")
    _run(roots, "r1", "other", transmit_bits=2)
    assert list(_provenance(out, "r1")["transmitted_features"]["scenes"]) == ["other"]


def test_a_run_without_the_option_writes_what_it_wrote_before(roots: tuple[Path, Path]) -> None:
    _, out = roots
    report = _run(roots, "plain")
    assert report.transmitted is None
    assert sorted(path.name for path in (out / "plain" / "coop").iterdir()) == ["boxes.parquet"]
    assert "transmitted_features" not in _provenance(out, "plain")
    cached = [path for path in (out / "plain" / "cache").rglob("*") if path.is_file()]
    assert len(cached) == 1 and "transmitted" not in cached[0].read_text(encoding="utf-8")
    _run(roots, "measured", transmit_bits=32)
    boxes = [(out / run / "coop" / "boxes.parquet").read_bytes() for run in ("plain", "measured")]
    assert boxes[0] == boxes[1]


def test_the_cache_keeps_the_sizes_and_keeps_bit_widths_apart(roots: tuple[Path, Path]) -> None:
    _, out = roots
    _run(roots, "r1", transmit_bits=8)
    path = out / "r1" / "coop" / "transmitted.json"
    first = path.read_bytes()
    again = _run(roots, "r1", transmit_bits=8, force=True)
    assert again.cache_hits == 1 and path.read_bytes() == first
    other = _run(roots, "r1", transmit_bits=4, force=True)
    assert other.cache_hits == 0 and parse_sizes(path.read_bytes()).bits == 4
    # Written again without the option, the scene has no sizes: they were the other boxes'.
    _run(roots, "r1", force=True)
    assert not path.exists() and "transmitted_features" not in _provenance(out, "r1")


def test_force_with_other_agents_runs_the_model_and_writes_their_sizes(
    roots: tuple[Path, Path],
) -> None:
    """The scene cached for all agents is not used: its sizes name agents the run did not ask."""
    _, out = roots
    _run(roots, "r1", transmit_bits=8)
    path = out / "r1" / "coop" / "transmitted.json"
    assert dict(parse_sizes(path.read_bytes()).frames[2].agents) == {"uav": 44}

    asked = ("mast", "vehicle")
    again = _run(roots, "r1", transmit_bits=8, force=True, agent_ids=asked)

    assert (again.status, again.reason, again.cache_hits) == ("complete", None, 0)
    sizes = parse_sizes(path.read_bytes())
    # The mast and the vehicle share one frame; in every other one the agent is alone.
    assert [dict(f.agents) for f in sizes.frames if f.agents] == [{"mast": 44}]
    assert {f.receiver for f in sizes.frames} == set(asked)
    provenance = _provenance(out, "r1")
    entry = provenance["transmitted_features"]["scenes"]["coop"]
    assert entry["transmitted_bytes"] == sizes.total_bytes == 44
    assert entry["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert sorted(provenance["agents"]) == list(asked)


@pytest.mark.parametrize(
    ("fault", "message"),
    [
        ("zero", "above 0"),
        ("stranger", "'nobody' is not an agent of this run"),
        ("switch", "must be the same in every frame"),
    ],
)
def test_a_plugin_that_reports_wrong_sizes_ends_the_run(
    roots: tuple[Path, Path], fault: str, message: str
) -> None:
    report = _run(roots, "r1", transmit_bits=8, misbehave=fault)
    assert report.status == "partial" and report.failed == ("coop",)
    assert report.reason is not None and message in report.reason
    assert report.reason.startswith("plugin_error: result.transmitted of the frame at ")
    assert not (roots[1] / "r1" / "coop").exists()


def test_a_run_into_a_linked_scene_folder_ends_with_the_reason(
    roots: tuple[Path, Path], tmp_path: Path
) -> None:
    _, out = roots
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "transmitted.json").write_text("kept", encoding="utf-8")
    (out / "r1").mkdir(parents=True)
    (out / "r1" / "coop").symlink_to(outside, target_is_directory=True)
    report = _run(roots, "r1", transmit_bits=8)
    assert report.status == "partial" and report.failed == ("coop",)
    assert report.reason is not None and "is a link" in report.reason
    assert str(tmp_path) not in report.reason
    assert [path.name for path in outside.iterdir()] == ["transmitted.json"]
    assert (outside / "transmitted.json").read_text(encoding="utf-8") == "kept"


def test_the_real_chain_names_the_model_it_cannot_measure(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The fake OpenCOOD's model is not a class the plugin knows: the run is refused by name."""
    pytest.importorskip("torch")
    manifest = copy_plugin_for_tests(tmp_path)
    checkpoint = write_checkpoint(tmp_path / "cobevt_lidar.zip", weights=torch_weights_bytes())
    scenes, predictions = tmp_path / "scenes", tmp_path / "predictions"
    write_scene(replace(cooperative_scene(), scene_id="coop"), scenes / "coop")
    with pytest.raises(SystemExit) as caught:
        main(
            [
                *("model", "run", "--manifest", str(manifest), "--scenes", str(scenes)),
                *("--out", str(predictions), "--run-id", "r1", "--model", MODEL),
                *("--option", f"checkpoint={checkpoint}", "--option", "transmit_bits=8"),
            ]
        )
    assert caught.value.code == 3
    shown = capsys.readouterr()
    assert "option transmit_bits=8: FakeModel is not a model class" in shown.out + shown.err
    assert not (predictions / "r1" / "coop" / "boxes.parquet").exists()
