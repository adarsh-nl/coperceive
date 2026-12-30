# SPDX-License-Identifier: Apache-2.0
"""Fusion weights in feature capture: the shares the OpenCOOD plugin reads from a model's
fusion, format version 2 of the frame index, and version 1 files next to it.

The stand-ins of ``tests/fake_model_plugin/feature_fakes.py`` have weights a test can work
out by hand; two tests use torch's own softmax and run where torch is installed. The end to
end tests run the real parent over ``feature_worker.py`` with its ``weights`` stand-in.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import numpy as np
import pytest
from coperceive.app.feature_view import FeatureIndexView
from coperceive.app.server import create_app
from coperceive.evaluation.predictions import read_boxes
from coperceive.models import capture as parent
from coperceive.models.batch import BatchReport, RunOptions, run_batch
from coperceive.models.capture import FeatureError, FeatureStore, parse_frame_index, read_planes
from coperceive.models.spec import load_manifest
from coperceive.store import write_scene
from coperceive.viewdata import pose_times
from fastapi.testclient import TestClient

from tests.cooperative import cooperative_scene
from tests.fake_model_plugin import MANIFEST as PLAIN
from tests.fake_model_plugin import feature_fakes as fakes
from tests.opencood_plugin import load

weights: Any = load("opencood_weights")
features: Any = load("opencood_features")

GOLDEN = Path(__file__).resolve().parent / "fixtures" / "feature_capture" / "v1"
POSE = {"qw": 1.0, "qx": 0.0, "qy": 0.0, "qz": 0.0, "tx": 12.5, "ty": -3.0, "tz": 0.25}
GRID: dict[str, Any] = {
    "frame": "body",
    "agent_id": "a",
    "world_from_body": POSE,
    "corner_xy_m": [-8.0, 3.0],
    "col_edge_xy_m": [16.0, 0.0],
    "row_edge_xy_m": [0.0, -6.0],
    "z_range_m": [-3.0, 1.0],
}
LAYERS = {"class": "PointPillarCoBEVT", "agent_layer": "backbone", "fused_layer": "fusion_net"}
FUSED_SHARE = {"measure": "fused_share", "layer": "backbone.fuse_modules.0.att", "reason": None}


def _close(found: Any, expected: Any) -> bool:
    gap: Any = np.abs(np.asarray(found, dtype=np.float64) - np.asarray(expected, dtype=np.float64))
    return bool((gap <= 1e-6).all())


# -- attentive fusion: the weights of the fused value ----------------------------------------


def _attentive(values: list[list[float]]) -> tuple[Any, Any, Any]:
    """One pass of the stand-in attentive fusion with four channels (its scale is 2) over
    agents whose first channel holds ``values`` (agents, six cells of a 2 x 3 map) and whose
    other channels are 0: the shares, what the index says of them, and the module."""
    model = fakes.PointPillarIntermediate()
    fusion = fakes.AttFusion(4)
    model.backbone.fuse_modules[0] = fusion
    hook = weights.WeightHook(model)
    batch = np.zeros((len(values), 4, 2, 3))
    batch[:, 0] = np.asarray(values).reshape(-1, 2, 3)
    hook.begin()
    fusion(fakes.FakeTensor(batch))
    shares, said = hook.take(len(values), 2, 3)
    return shares, said, fusion.att


def test_two_agents_weights_worked_out_by_hand() -> None:
    # The first agent holds 2 everywhere, so its score for a value v is 2 v / 2 = v. In cell
    # (0, 0) the scores are 2 and 2 + ln 3, so the weights are 1 / 4 and 3 / 4; in cell
    # (1, 2) they are 2 and 2 - ln 3, so 3 / 4 and 1 / 4; elsewhere both are 2: a half each.
    other = [2 + math.log(3), 2.0, 2.0, 2.0, 2.0, 2 - math.log(3)]
    shares, said, attention = _attentive([[2.0] * 6, other])
    assert said == FUSED_SHARE
    assert _close(shares[0], [[0.25, 0.5, 0.5], [0.5, 0.5, 0.75]])
    assert _close(shares[1], [[0.75, 0.5, 0.5], [0.5, 0.5, 0.25]])
    # They are the row the module itself used for the agent it fuses into.
    assert _close(shares.reshape(2, 6), attention.weights[:, 0].T)


def test_three_agents_one_alone_and_agents_without_features() -> None:
    three = [[2.0] * 6, [2 + math.log(3)] * 6, [2 + math.log(4)] * 6]
    shares, _, _ = _attentive(three)
    for share, expected in zip(shares, (1 / 8, 3 / 8, 4 / 8), strict=True):
        assert _close(share, np.full((2, 3), expected))
    alone, said, _ = _attentive([[0.0, 1.0, 2.0, 3.0, 4.0, 5.0]])
    assert said == FUSED_SHARE and alone.tolist() == [[[1.0] * 3] * 2]
    # This fusion has no mask: with no features anywhere the scores are equal, and so are
    # the weights, which is what the format's page says of it.
    nothing, _, _ = _attentive([[0.0] * 6, [0.0] * 6])
    assert _close(nothing, np.full((2, 2, 3), 0.5))


def test_an_attention_that_is_not_the_known_one_gives_no_weights() -> None:
    """The class names fit but the module computes something else: the weights worked out from
    its inputs do not give its output, so they are not shown."""
    model = fakes.PointPillarIntermediate(attention=True)
    fusion: Any = model.backbone.fuse_modules[0]
    attention: Any = fusion.att
    attend: Any = attention.function

    def louder(*values: Any) -> Any:
        return fakes.FakeTensor(attend(*values).array * 1.5)

    attention.function = louder
    hook = weights.WeightHook(model)
    hook.begin()
    model(fakes.features_for(2, 0))
    shares, said = hook.take(2, 3, 4)
    assert shares is None and said["measure"] is None and said["layer"] is None
    assert "do not give its own output" in said["reason"]


# -- window attention ------------------------------------------------------------------------


def _window_model(scores: Any, *, blocks: int = 1, window: tuple[int, int, int] = (3, 2, 2)) -> Any:
    model = fakes.PointPillarCoBEVT(shrink=False, compress=False)
    other = np.zeros_like(scores)
    layers = [fakes.SwapFusionBlockMask(other, window) for _ in range(blocks - 1)]
    layers.append(fakes.SwapFusionBlockMask(scores, window))
    model.fusion_net = fakes.SwapFusionEncoder(*layers)
    return model


def _window_scores() -> Any:
    """Two windows of 2 x 2 cells side by side (a 2 x 4 map), two heads, three agent slots of
    which the third is empty and masked. Tokens 0 to 3 are the first agent's cells, 4 to 7
    the second's, 8 to 11 the empty slot's."""
    scores = np.zeros((2, 2, 12, 12))
    scores[:, :, :, 8:] = -np.inf
    # Left window: in head 0 every token gives each cell of the second agent e^(ln 3) = 3
    # against 1, so 12 / 16 = 0.75 of its attention; head 1 gives 0.5. Their mean is 0.625.
    scores[0, 0, :, 4:8] = math.log(3)
    # Right window, its first cell (0, 2): only the first agent's token prefers the second
    # agent, by 3 to 1 in both heads: (0.75 + 0.5 + 0.5) / 3 over the three slots.
    scores[1, :, 0, 4:8] = math.log(3)
    # Right window, its last cell (1, 3): every slot's token gives one cell of the second
    # agent 5 against 1, so that agent gets (5 + 3) / 12.
    scores[1, :, [3, 7, 11], 4] = math.log(5)
    return scores


def test_window_attention_is_averaged_over_heads_and_slots_and_added_over_the_window() -> None:
    model = _window_model(_window_scores(), blocks=2)
    hook = weights.WeightHook(model)
    hook.begin()
    model(fakes.features_for(2, 0, rows=2, cols=4))
    shares, said = hook.take(2, 2, 4)
    layer = "fusion_net.layers.1.window_attention.fn.attend"  # the last block's
    assert said == {"measure": "attention_share", "layer": layer, "reason": None}
    second = np.array([[0.625, 0.625, 1.75 / 3, 0.5], [0.625, 0.625, 0.5, 8 / 12]])
    assert _close(shares[1], second) and _close(shares[0], 1 - second)
    assert shares.shape == (2, 2, 4)  # the masked slot has no plane


# A 4 x 6 map whose cells are numbered window by window (rows of windows, then columns), and
# inside a window row by row: what the cells of six 2 x 2 windows, three across and two down,
# and of four windows of two rows and three columns must look like on the map.
_SQUARE_WINDOWS = [
    [1, 2, 5, 6, 9, 10],
    [3, 4, 7, 8, 11, 12],
    [13, 14, 17, 18, 21, 22],
    [15, 16, 19, 20, 23, 24],
]
_WIDE_WINDOWS = [
    [1, 2, 3, 7, 8, 9],
    [4, 5, 6, 10, 11, 12],
    [13, 14, 15, 19, 20, 21],
    [16, 17, 18, 22, 23, 24],
]


@pytest.mark.parametrize(
    ("height", "width", "numbers"), [(2, 2, _SQUARE_WINDOWS), (2, 3, _WIDE_WINDOWS)]
)
def test_every_window_and_cell_lands_at_its_place_on_the_map(
    height: int, width: int, numbers: list[list[int]]
) -> None:
    """In cell number ``n`` the tokens of both agents give each cell of the second agent ``n``
    against 1, so that agent's share is ``n / (n + 1)``: another value in every cell."""
    cells = height * width
    scores = np.zeros((24 // cells, 1, 2 * cells, 2 * cells))
    for n in range(1, 25):
        window, cell = divmod(n - 1, cells)
        scores[window, 0, [cell, cells + cell], cells:] = math.log(n)
    model = _window_model(scores, window=(2, height, width))
    hook = weights.WeightHook(model)
    hook.begin()
    model(fakes.features_for(2, 0, rows=4, cols=6))
    shares, said = hook.take(2, 4, 6)
    assert said["measure"] == "attention_share", said
    n_at = np.array(numbers)
    assert _close(shares[1], n_at / (n_at + 1)) and _close(shares[0], 1 / (n_at + 1))


def test_one_agent_alone_in_a_window_model_has_every_share() -> None:
    scores = np.zeros((2, 2, 12, 12))
    scores[:, :, :, 4:] = -np.inf
    model = _window_model(scores)
    hook = weights.WeightHook(model)
    hook.begin()
    model(fakes.features_for(1, 0, rows=2, cols=4))
    shares, _ = hook.take(1, 2, 4)
    assert _close(shares, np.ones((1, 2, 4)))


def test_attention_that_goes_to_empty_slots_or_other_maps_gives_a_reason() -> None:
    model = _window_model(np.zeros((2, 2, 12, 12)))  # nothing masks the third slot
    hook = weights.WeightHook(model)
    hook.begin()
    model(fakes.features_for(2, 0, rows=2, cols=4))
    shares, said = hook.take(2, 2, 4)
    assert shares is None and "away from adding up to 1" in said["reason"]
    shares, said = hook.take(2, 4, 4)
    assert shares is None and "do not tile a 4 x 4 map" in said["reason"]
    shares, said = hook.take(4, 2, 4)
    assert shares is None and "3 of the 4 agents" in said["reason"]
    hook.begin()  # no forward pass since
    shares, said = hook.take(2, 2, 4)
    assert shares is None and "did not run in this forward pass" in said["reason"]


# -- maximum over agents ---------------------------------------------------------------------


def test_a_maximum_gives_each_agent_the_channels_it_wins() -> None:
    model = fakes.PointPillarFCooper(shrink=False, compress=False)
    model.fusion_net = fakes.SpatialFusion()
    hook = weights.WeightHook(model)
    hook.begin()
    # Four channels of one cell: the second agent wins two, and the two ties count a half.
    model(fakes.FakeTensor(np.array([[1, 5, 0, 1], [3, 5, 0, 2]]).reshape(2, 4, 1, 1)))
    shares, said = hook.take(2, 1, 1)
    assert said == {"measure": "channel_share", "layer": "fusion_net", "reason": None}
    assert shares.tolist() == [[[0.25]], [[0.75]]]


# -- models without weights, and what a hook may not do --------------------------------------


def _unmasked() -> Any:
    model = fakes.PointPillarCoBEVT()
    model.fusion_net = fakes.SwapFusionEncoder(fakes.SwapFusionBlock())
    return model


@pytest.mark.parametrize(
    ("model", "reason"),
    [
        (fakes.UnknownModel(), "UnknownModel is not a model class whose fusion"),
        (fakes.PointPillarCoBEVT(), "fusion_net is a FakeModule, not the SwapFusionEncoder"),
        (fakes.PointPillarFCooper(), "fusion_net is a FakeModule, not the SpatialFusion"),
        (fakes.PointPillarIntermediate(), "backbone.fuse_modules.0 is a FakeModule, not the Att"),
        (_unmasked(), "turns the fusion's agent mask off"),
        (None, "NoneType is not a model class"),
    ],
)
def test_a_fusion_the_plugin_does_not_know_has_no_weights(model: Any, reason: str) -> None:
    hook = weights.WeightHook(model)
    hook.begin()
    shares, said = hook.take(2, 3, 4)
    assert shares is None and said["measure"] is None and reason in said["reason"]
    assert hook.describe().startswith("fusion weights not available: ")
    hook.remove()


def test_the_weights_hook_changes_no_output_and_is_removed_with_the_others() -> None:
    model = fakes.PointPillarIntermediate(attention=True)
    fusion: Any = model.backbone.fuse_modules[0]
    attention: Any = fusion.att
    plain = model(fakes.features_for(2, 3))
    assert features.ModelHooks(model).weights is None  # not asked for: no third hook
    assert attention.hooks == {}
    hooks = features.ModelHooks(model, weights=True)
    assert len(attention.hooks) == 1
    hooks.begin()
    hooked = model(fakes.features_for(2, 3))
    assert {key: value.array.tolist() for key, value in hooked.items()} == {
        key: value.array.tolist() for key, value in plain.items()
    }
    shares, said = hooks.weights.take(2, 3, 4)
    assert said == FUSED_SHARE and _close(shares.sum(axis=0), np.ones((3, 4)))
    hooks.remove()
    assert attention.hooks == {}


# -- torch's own softmax ---------------------------------------------------------------------


def test_the_weights_worked_out_are_the_ones_torch_uses() -> None:
    torch = pytest.importorskip("torch")
    seen: list[Any] = []

    class ScaledDotProductAttention(torch.nn.Module):
        sqrt_dim = 8.0**0.5

        def forward(self, query: Any, key: Any, value: Any) -> Any:
            scores = torch.einsum("cqd,ckd->cqk", query, key) / self.sqrt_dim
            seen.append(torch.softmax(scores, dim=-1))
            return torch.einsum("cqk,ckd->cqd", seen[-1], value)

    class AttFusion(torch.nn.Module):
        def forward(self, tensor: Any) -> Any:
            layers: Any = self
            _, channels, rows, cols = tensor.shape
            cells = tensor.flatten(2).permute(2, 0, 1)
            fused = layers.att(cells, cells, cells)[:, 0]
            return fused.T.reshape(1, channels, rows, cols)

    fusion: Any = AttFusion()
    fusion.att = ScaledDotProductAttention()
    model = fakes.PointPillarIntermediate()
    model.backbone.fuse_modules[0] = fusion
    batch = torch.randn(3, 8, 5, 7, generator=torch.Generator().manual_seed(7))
    with torch.no_grad():
        plain = fusion(batch)
        hook = weights.WeightHook(model)
        hook.begin()
        assert torch.equal(fusion(batch), plain)
    shares, said = hook.take(3, 5, 7)
    assert said == FUSED_SHARE
    assert _close(shares.reshape(3, 35), seen[-1][:, 0].T.numpy())
    hook.remove()
    assert len(fusion.att._forward_hooks) == 0  # noqa: SLF001


def test_window_and_channel_shares_from_torch_tensors() -> None:
    torch = pytest.importorskip("torch")

    class Attention(torch.nn.Module):
        window_size = (3, 2, 2)

        def forward(self, scores: Any) -> Any:
            layers: Any = self
            return layers.attend(scores)

    class SpatialFusion(torch.nn.Module):
        def forward(self, tensor: Any) -> Any:
            return tensor.max(dim=0, keepdim=True).values

    attention: Any = Attention()
    attention.attend = torch.nn.Sequential(torch.nn.Softmax(dim=-1))
    model = _window_model(_window_scores())
    model.fusion_net.layers[0].window_attention.fn = attention
    hook = weights.WeightHook(model)
    hook.begin()
    attention(torch.tensor(_window_scores(), dtype=torch.float32))
    shares, _ = hook.take(2, 2, 4)
    assert _close(shares[1], [[0.625, 0.625, 1.75 / 3, 0.5], [0.625, 0.625, 0.5, 8 / 12]])

    largest: Any = SpatialFusion()
    cooper = fakes.PointPillarFCooper()
    cooper.fusion_net = largest
    hook = weights.WeightHook(cooper)
    hook.begin()
    largest(torch.tensor([[1.0, 5, 0, 1], [3, 5, 0, 2]]).reshape(2, 4, 1, 1))
    shares, _ = hook.take(2, 1, 1)
    assert shares.tolist() == [[[0.25]], [[0.75]]]


# -- the format: version 2, and version 1 files ----------------------------------------------


def _documents(shares: Any, said: dict[str, Any] | None, time_us: int = 100) -> tuple[bytes, bytes]:
    first = np.array([[0.0, 51.0, 102.0], [153.0, 204.0, 255.0]])
    index, planes = features.frame_documents(
        scene_id="coop",
        time_us=time_us,
        agent_ids=["a", "b"],
        agent_planes=np.array([first, first / 2.0]),
        fused_plane=np.zeros((2, 3)),
        grid=GRID,
        model=LAYERS if said is None else {**LAYERS, "weights": said},
        shares=shares,
    )
    return cast(bytes, index), cast(bytes, planes)


def _shares() -> Any:
    first = np.array([[0.0, 0.2, 0.4], [0.6, 0.8, 1.0]])
    return np.array([first, 1.0 - first])


def _weighted(**changes: object) -> bytes:
    document = cast(dict[str, Any], json.loads(_documents(_shares(), FUSED_SHARE)[0]))
    document.update(changes)
    return json.dumps(document).encode("utf-8")


def _planes_with(position: int, **changes: object) -> list[dict[str, Any]]:
    planes = cast(list[dict[str, Any]], json.loads(_weighted())["planes"])
    planes[position].update(changes)
    return planes


def test_weights_round_trip_from_the_plugin_writer_to_the_parent_reader() -> None:
    index_bytes, planes_bytes = _documents(_shares(), FUSED_SHARE)
    index = parse_frame_index(index_bytes)
    assert index.weights == parent.Weights("fused_share", "backbone.fuse_modules.0.att", None)
    kinds = [(plane.kind, plane.agent_id) for plane in index.planes]
    assert kinds == [("agent", "a"), ("agent", "b"), ("fused", None), ("weight", "a")] + [
        ("weight", "b")
    ]
    assert index.planes_bytes == 30 == len(planes_bytes)
    # By hand: a share of 0.2 is the byte 51, and 1 is 255, whatever else the plane holds.
    ours, theirs = read_planes(index, planes_bytes)[3:]
    assert ours.tolist() == [[0, 51, 102], [153, 204, 255]]
    assert theirs.tolist() == [[255, 204, 153], [102, 51, 0]]
    assert [plane.scale for plane in index.planes[3:]] == [1 / 255, 1 / 255]


def test_a_frame_without_weights_says_why_and_keeps_its_maps() -> None:
    index_bytes, planes_bytes = _documents(None, weights.missing("no  fusion\nhere " + "x" * 400))
    index = parse_frame_index(index_bytes)
    assert [plane.kind for plane in index.planes] == ["agent", "agent", "fused"]
    assert index.weights is not None and index.weights.measure is None
    assert str(index.weights.reason).startswith("no fusion here xxx")
    assert len(str(index.weights.reason)) == parent.TEXT_LIMIT == weights.REASON_LIMIT
    assert len(read_planes(index, planes_bytes)) == 3


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (_weighted(format_version=1), "model must be an object"),
        (_weighted(planes=json.loads(_weighted())["planes"][:4]), "one weight plane per agent"),
        (_weighted(planes=json.loads(_weighted())["planes"][:3]), "one weight plane per agent"),
        (_weighted(planes=_planes_with(4, agent_id="a")), "in the agents' order"),
        (_weighted(planes=_planes_with(4, agent_id=None)), "agent_id"),
        (_weighted(planes=_planes_with(4, rows=3, cols=2)), "fused plane's size"),
        (_weighted(planes=_planes_with(3, scale=0.5)), "scale 1/255"),
        (_weighted(planes=_planes_with(3, non_finite=1)), "scale 1/255"),
        (_weighted(planes=_planes_with(0, kind="weight", scale=1 / 255)), "then the fused"),
        (_weighted(model={**LAYERS, "weights": None}), "model.weights"),
        (_weighted(model={**LAYERS, "weights": {**FUSED_SHARE, "measure": "x"}}), "measure"),
        (_weighted(model={**LAYERS, "weights": {**FUSED_SHARE, "reason": "why"}}), "measure"),
        (_weighted(model={**LAYERS, "weights": {**FUSED_SHARE, "layer": ""}}), "layer"),
        (_weighted(model={**LAYERS, "weights": {**FUSED_SHARE, "measure": None}}), "no layer"),
        (_weighted(model={**LAYERS, "weights": weights.missing("why")}), "nothing otherwise"),
    ],
)
def test_the_reader_refuses_weights_that_do_not_follow_the_format(
    data: bytes, message: str
) -> None:
    with pytest.raises(FeatureError, match=message):
        parse_frame_index(data)


def test_a_version_1_file_is_read_and_the_writer_still_makes_it() -> None:
    """``tests/fixtures/feature_capture/v1`` holds a frame as version 1 wrote it. It stays as
    it is: the reader takes it, without a word on weights, and a request that does not name
    version 2 (an older coperceive) still gets exactly these bytes."""
    index_bytes = (GOLDEN / "100.features.json").read_bytes()
    planes_bytes = (GOLDEN / "100.features.bin").read_bytes()
    index = parse_frame_index(index_bytes)
    assert index.weights is None
    assert [plane.kind for plane in index.planes] == ["agent", "agent", "fused"]
    assert read_planes(index, planes_bytes)[0].tolist() == [[0, 51, 102], [153, 204, 255]]
    assert _documents(None, None) == (index_bytes, planes_bytes)


def test_both_sides_agree_on_what_a_weight_plane_is() -> None:
    assert parent.WEIGHT_SCALE == weights.WEIGHT_SCALE
    # A reader of 1 to 64 agents in version 1 takes as many with their weights in version 2.
    assert (parent.MAX_WEIGHTED_PLANES + 1) // 2 == parent.MAX_PLANES


@pytest.mark.parametrize(("asked", "version"), [(None, 1), (1, 1), (2, 2), (3, 2)])
def test_a_session_writes_the_version_the_parent_reads(
    tmp_path: Path, asked: int | None, version: int
) -> None:
    logs: list[str] = []
    model = fakes.PointPillarIntermediate(attention=True)
    session = features.CaptureSession(logs.append)
    request: dict[str, Any] = {"max_bytes": 100_000}
    if asked is not None:
        request["format_version"] = asked
    message = {"scene_id": "coop", "work_dir": str(tmp_path), "capture": {"features": request}}
    session.configure(message, fakes.FakeEngine(model), "m")
    session.begin()
    model(fakes.features_for(2, 0))
    session.finish_frame(0, ["a", "b"], "a", POSE)
    folder = tmp_path / "artifacts" / "m" / "features" / "coop"
    document = json.loads((folder / "0.features.json").read_text(encoding="utf-8"))
    assert document["format_version"] == version
    assert len(document["planes"]) == (3 if version == 1 else 5)
    said = [line for line in logs if line.startswith("fusion weights")]
    layer = "backbone.fuse_modules.0.att"
    expected = [] if version == 1 else [f"fusion weights on: fused_share from {layer}"]
    assert said == expected
    session.close()


# -- end to end: the parent, the run folder and the routes -----------------------------------


@pytest.fixture
def scenes(tmp_path: Path) -> Path:
    root = tmp_path / "scenes"
    write_scene(replace(cooperative_scene(), scene_id="coop"), root / "coop")
    (root / "coop" / "COMPLETE.json").write_text("{}\n", encoding="utf-8")
    return root


def _run(scenes: Path, run_id: str, **options: Any) -> BatchReport:
    return run_batch(
        load_manifest(PLAIN.with_name("feature-model.yaml")),
        scenes,
        scenes / "predictions",
        run_id,
        RunOptions(**options),
        created_utc="2026-10-18T12:00:00Z",
        parent_env={"PATH": os.environ.get("PATH", "/usr/bin"), "HOME": str(scenes)},
    )


def _served(scenes: Path, run_id: str) -> tuple[Any, dict[str, Any]]:
    client: Any = TestClient(create_app(root=scenes, token=None))
    response = client.get(f"/api/scenes/coop/predictions/{run_id}/features")
    assert response.status_code == 200, response.text
    FeatureIndexView.model_validate(response.json())
    return client, response.json()


def test_a_run_stores_the_weights_and_the_routes_serve_them(scenes: Path) -> None:
    report = _run(scenes, "w", capture_features=True, options={"misbehave": "weights"})
    assert report.status == "complete" and report.weights_missing is None
    plain = _run(scenes, "plain", options={"misbehave": "weights"})
    assert plain.weights_missing is None  # nothing was asked for, so nothing is missing
    out = scenes / "predictions"
    assert read_boxes(out, "w", "coop") == read_boxes(out, "plain", "coop")

    client, body = _served(scenes, "w")
    assert body["format_version"] == 1
    for frame in body["frames"]:
        assert frame["weights"] == FUSED_SHARE
        agents = [plane["agent_id"] for plane in frame["planes"] if plane["kind"] == "agent"]
        shares = [plane for plane in frame["planes"] if plane["kind"] == "weight"]
        assert [plane["agent_id"] for plane in shares] == agents
        data = client.get(f"/api/scenes/coop/predictions/w/features/{frame['time_us']}").content
        assert len(data) == frame["bytes"]
        cells: list[list[int]] = [
            list(data[plane["offset"] : plane["offset"] + plane["rows"] * plane["cols"]])
            for plane in shares
        ]
        assert all(len(plane) == shares[0]["rows"] * shares[0]["cols"] for plane in cells)
        total = np.sum(np.array(cells, dtype=np.int64), axis=0)
        assert int(np.abs(total - 255).max()) <= len(agents) // 2  # half a step per agent
    assert len(body["frames"]) == len(pose_times(replace(cooperative_scene(), scene_id="coop")))


def test_a_run_of_a_model_without_weights_says_so_and_keeps_its_maps(scenes: Path) -> None:
    report = _run(scenes, "none", capture_features=True)
    assert report.features is not None and report.features.startswith("feature capture complete")
    reason = "fusion_net is a FakeModule, not the SwapFusionEncoder"
    assert str(report.weights_missing).startswith("fusion weights not available: ")
    assert reason in str(report.weights_missing)
    _, body = _served(scenes, "none")
    assert body["status"] == "complete"
    for frame in body["frames"]:
        assert {plane["kind"] for plane in frame["planes"]} == {"agent", "fused"}
        assert frame["weights"]["measure"] is None and reason in frame["weights"]["reason"]


def test_the_budget_counts_the_weight_planes(tmp_path: Path) -> None:
    index, planes = _documents(_shares(), FUSED_SHARE)
    needed = len(index) + len(planes)
    for budget, status in ((needed, "complete"), (needed - 1, "partial")):
        run_dir, work = tmp_path / str(budget) / "r1", tmp_path / str(budget) / "work"
        store = FeatureStore(run_dir, work, "m", requested=True, max_bytes=budget, stored=None)
        assert store.request() == {"features": {"max_bytes": budget, "format_version": 2}}
        store.begin_scene("coop")
        folder = work / "artifacts" / "m" / "features" / "coop"
        folder.mkdir(parents=True)
        (folder / "100.features.bin").write_bytes(planes)
        (folder / "100.features.json").write_bytes(index)
        store.accept(100, ["100.features.bin", "100.features.json"])
        assert store.status == status


@pytest.mark.parametrize(
    ("reasons", "line"),  # per frame the reason it has no weights, "" for one that has them
    [
        (["", ""], None),
        (["", "a\nb\x1b", ""], "missing for 1 of 3 frames; reason at the first of them: a b"),
        (["", "one", "two"], "missing for 2 of 3 frames; reason at the first of them: one"),
        (["one", "two"], "not available: one"),
    ],
)
def test_the_command_counts_the_frames_without_weights(
    tmp_path: Path, reasons: list[str], line: str | None
) -> None:
    """One frame that fails its check does not make the command say the run has no weights."""
    work = tmp_path / "work"
    store = FeatureStore(
        tmp_path / "r1", work, "m", requested=True, max_bytes=1_000_000, stored=None
    )

    def offer_scene(stated: list[str]) -> None:
        store.begin_scene("coop")
        folder = work / "artifacts" / "m" / "features" / "coop"
        folder.mkdir(parents=True)
        for time_us, reason in enumerate(stated):
            said = {"measure": None, "layer": None, "reason": reason} if reason else FUSED_SHARE
            index, planes = _documents(None if reason else _shares(), said, time_us)
            (folder / f"{time_us}.features.bin").write_bytes(planes)
            (folder / f"{time_us}.features.json").write_bytes(index)
            store.accept(time_us, [f"{time_us}.features.bin", f"{time_us}.features.json"])

    offer_scene(["of a scene that failed", ""])
    store.abandon_scene()  # its frames are not kept, so they do not count
    assert store.describe_weights() is None
    offer_scene(reasons)
    store.finish_scene()
    assert store.status == "complete"
    assert store.describe_weights() == (None if line is None else f"fusion weights {line}")


def test_a_run_folder_with_version_1_frames_is_still_served(scenes: Path) -> None:
    """A run made before the weights: its frame is the golden file, listed as the store lists
    one. The routes serve it with ``weights`` null."""
    _run(scenes, "old", capture_features=True)
    folder = scenes / "predictions" / "old" / "coop" / "features"
    for path in folder.iterdir():
        path.unlink()
    files = [GOLDEN / "100.features.json", GOLDEN / "100.features.bin"]
    hashes = [hashlib.sha256(path.read_bytes()).hexdigest() for path in files]
    size = sum(path.stat().st_size for path in files)
    for path in files:
        (folder / path.name).write_bytes(path.read_bytes())
    entry = {"time_us": 100, "index": files[0].name, "index_sha256": hashes[0]}
    entry.update({"planes": files[1].name, "planes_sha256": hashes[1], "bytes": size})
    listing = {"format": "coperceive-feature-index", "format_version": 1, "scene_id": "coop"}
    data = json.dumps({**listing, "frames": [entry]}).encode("utf-8")
    (folder / "index.json").write_bytes(data)
    run_json = scenes / "predictions" / "old" / "run.json"
    document = json.loads(run_json.read_text(encoding="utf-8"))
    document["provenance"]["feature_capture"]["scenes"]["coop"].update(
        {"index_bytes": len(data), "index_sha256": hashlib.sha256(data).hexdigest()}
        | {"frames": 1, "bytes": size}
    )
    run_json.write_text(json.dumps(document), encoding="utf-8")
    _, body = _served(scenes, "old")
    (frame,) = body["frames"]
    assert frame["weights"] is None
    assert [plane["kind"] for plane in frame["planes"]] == ["agent", "agent", "fused"]
