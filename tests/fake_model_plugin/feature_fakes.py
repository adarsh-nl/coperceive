# SPDX-License-Identifier: Apache-2.0
"""Stand-ins for the feature-capture and transmitted-feature tests that need no torch: a
tensor, a module with forward hooks, and small models named as the classes the OpenCOOD
plugin knows.

Written for these tests from the hook interface alone (``register_forward_hook`` returns a
handle with ``remove``; a hook is called with the module, its inputs and its output, and a
pre-hook with the module and its inputs; what either returns replaces the value). The
layers compute simple arithmetic chosen so that a test can work the planes out by hand;
nothing here comes from OpenCOOD.
"""

from __future__ import annotations

import builtins
from collections.abc import Callable
from typing import Any, cast

import numpy as np

Hook = Callable[[Any, Any, Any], Any]


class FakeTensor:
    """The few tensor methods the capture hooks call, over a numpy array."""

    def __init__(self, values: Any) -> None:
        self.array = np.asarray(values, dtype=np.float64)

    @property
    def shape(self) -> tuple[int, ...]:
        return self.array.shape

    def detach(self) -> FakeTensor:
        return self

    def float(self) -> FakeTensor:
        return FakeTensor(self.array.astype(np.float32))

    def abs(self) -> FakeTensor:
        return FakeTensor(np.abs(self.array))

    def mean(self, dim: int) -> FakeTensor:
        return FakeTensor(self.array.mean(axis=dim))

    def sum(self, dim: int, keepdim: bool = False) -> FakeTensor:
        return FakeTensor(self.array.sum(axis=dim, keepdims=keepdim))

    def max(self) -> FakeTensor:
        return FakeTensor(self.array.max())

    def softmax(self, dim: int) -> FakeTensor:
        powers = np.exp(self.array - self.array.max(axis=dim, keepdims=True))
        return FakeTensor(powers / powers.sum(axis=dim, keepdims=True))

    def reshape(self, *shape: int) -> FakeTensor:
        return FakeTensor(self.array.reshape(*shape))

    def eq(self, other: FakeTensor) -> FakeTensor:
        return FakeTensor(self.array == other.array)

    def __mul__(self, other: FakeTensor) -> FakeTensor:
        return FakeTensor(self.array * other.array)

    def __sub__(self, other: FakeTensor) -> FakeTensor:
        return FakeTensor(self.array - other.array)

    def __truediv__(self, other: Any) -> FakeTensor:
        return FakeTensor(self.array / (other.array if isinstance(other, FakeTensor) else other))

    def __float__(self) -> builtins.float:
        return builtins.float(self.array)

    def cpu(self) -> FakeTensor:
        return self

    def numpy(self) -> Any:
        return self.array.astype(np.float32)

    def clone(self) -> FakeTensor:
        return FakeTensor(self.array.copy())

    def new_tensor(self, values: Any) -> FakeTensor:
        return FakeTensor(values)

    def __getitem__(self, index: Any) -> FakeTensor:
        return FakeTensor(self.array[index])

    def __setitem__(self, index: Any, value: FakeTensor) -> None:
        self.array[index] = value.array


class _Handle:
    def __init__(self, hooks: dict[int, Any], key: int) -> None:
        self._hooks, self._key = hooks, key

    def remove(self) -> None:
        self._hooks.pop(self._key, None)


class FakeModule:
    """A callable layer with forward hooks: ``hooks`` and ``pre_hooks`` hold the ones
    registered now."""

    def __init__(self, function: Callable[[Any], Any]) -> None:
        self.function: Callable[..., Any] = function
        self.hooks: dict[int, Hook] = {}
        self.pre_hooks: dict[int, Callable[[Any, Any], Any]] = {}
        self._next = 0

    def register_forward_hook(self, hook: Hook) -> _Handle:
        self._next += 1
        self.hooks[self._next] = hook
        return _Handle(self.hooks, self._next)

    def register_forward_pre_hook(self, hook: Callable[[Any, Any], Any]) -> _Handle:
        self._next += 1
        self.pre_hooks[self._next] = hook
        return _Handle(self.pre_hooks, self._next)

    def __call__(self, *values: Any) -> Any:
        for pre_hook in list(self.pre_hooks.values()):
            changed = pre_hook(self, values)
            if changed is not None:
                values = changed
        output = self.function(*values)
        for hook in list(self.hooks.values()):
            replaced = hook(self, values, output)
            if replaced is not None:
                output = replaced
        return output


def _scaled(factor: float) -> FakeModule:
    return FakeModule(lambda tensor: FakeTensor(tensor.array * factor))


def _fused() -> FakeModule:
    """One map from all agents: the largest value over the agents, cell by cell."""
    return FakeModule(lambda tensor: FakeTensor(tensor.array.max(axis=0, keepdims=True)))


class FakeCompressor(FakeModule):
    """An encoder that keeps the first channel times ``factor`` and a decoder that rebuilds
    both channels, the second as the negative of the first (as ``features_for`` makes them).

    With ``stages`` the encoder is a plain list of two layers that this module runs itself.
    """

    def __init__(self, factor: float, *, stages: bool = False) -> None:
        keep = FakeModule(lambda tensor: FakeTensor(tensor.array[:, :1] * factor))
        self.stages = [_scaled(1.0), keep] if stages else [keep]
        self.encoder: Any = self.stages if stages else keep
        super().__init__(self._run)

    def _run(self, tensor: Any) -> Any:
        for stage in self.stages:
            tensor = stage(tensor)
        return FakeTensor([[agent[0], -agent[0]] for agent in tensor.array])


# Fusions that weigh their agents, named as the classes the plugin reads weights from.


class ScaledDotProductAttention(FakeModule):
    """Attention among the rows of each cell; ``weights`` keeps the last pass's own."""

    def __init__(self, channels: int) -> None:
        self.sqrt_dim = channels**0.5
        self.weights: Any = None
        super().__init__(cast(Callable[[Any], Any], self._attend))  # three inputs, not one

    def _attend(self, query: FakeTensor, key: FakeTensor, value: FakeTensor) -> FakeTensor:
        scores = FakeTensor(query.array @ key.array.transpose(0, 2, 1) / self.sqrt_dim)
        self.weights = scores.softmax(dim=2).array
        return FakeTensor(self.weights @ value.array)


class AttFusion(FakeModule):
    """Every agent attends to every agent at its own cell; the first agent's row is kept."""

    def __init__(self, channels: int = 2) -> None:
        self.att = ScaledDotProductAttention(channels)
        super().__init__(self._fuse)

    def _fuse(self, tensor: FakeTensor) -> FakeTensor:
        agents, channels, rows, cols = tensor.shape
        cells = FakeTensor(tensor.array.reshape(agents, channels, -1).transpose(2, 0, 1))
        kept = self.att(cells, cells, cells).array[:, 0]
        return FakeTensor(kept.T.reshape(1, channels, rows, cols))


class Attention(FakeModule):
    """Window attention over ``(agent slots, window rows, window columns)`` tokens, with the
    scores a test chose: ``(windows, heads, tokens, tokens)``. The features pass unchanged."""

    def __init__(self, scores: Any, window_size: tuple[int, int, int]) -> None:
        self.window_size = list(window_size)
        self.scores = FakeTensor(scores)
        self.attend = FakeModule(lambda tensor: tensor.softmax(dim=3))
        super().__init__(self._attend_and_pass)

    def _attend_and_pass(self, tensor: FakeTensor) -> FakeTensor:
        self.attend(self.scores)
        return tensor


class _Residual:
    def __init__(self, fn: Attention) -> None:
        self.fn = fn


class SwapFusionBlockMask:
    def __init__(self, scores: Any, window_size: tuple[int, int, int]) -> None:
        self.window_attention = _Residual(Attention(scores, window_size))


class SwapFusionBlock:
    """The block of a config without the agent mask."""


class SwapFusionEncoder(FakeModule):
    """Runs each block's window attention; the fused map is the largest value over agents."""

    def __init__(self, *blocks: Any) -> None:
        self.layers = list(blocks)
        super().__init__(self._fuse)

    def _fuse(self, tensor: FakeTensor) -> FakeTensor:
        for block in self.layers:
            tensor = block.window_attention.fn(tensor)
        return FakeTensor(tensor.array.max(axis=0, keepdims=True))


class SpatialFusion(FakeModule):
    """The largest value over the agents, channel by channel."""

    def __init__(self) -> None:
        super().__init__(lambda tensor: FakeTensor(tensor.array.max(axis=0, keepdims=True)))


class PointPillarCoBEVT:
    """A backbone, optionally a shrink layer (x2) and a compressor (x3), then a fusion."""

    def __init__(self, *, shrink: bool = True, compress: bool = True) -> None:
        self.backbone = FakeModule(lambda tensor: {"spatial_features_2d": tensor})
        if shrink:
            self.shrink_conv = _scaled(2.0)
        if compress:
            self.naive_compressor = FakeCompressor(3.0)
        self.fusion_net: FakeModule = _fused()

    def __call__(self, tensor: FakeTensor) -> dict[str, Any]:
        features = self.backbone(tensor)["spatial_features_2d"]
        if hasattr(self, "shrink_conv"):
            features = self.shrink_conv(features)
        if hasattr(self, "naive_compressor"):
            features = self.naive_compressor(features)
        return {"psm": self.fusion_net(features)}


class PointPillarFCooper(PointPillarCoBEVT):
    """The same module names as the class above; a second name the plugin knows."""


class _FusingBackbone:
    def __init__(self, *, compress: bool, attention: bool) -> None:
        self.blocks = [_scaled(2.0), _scaled(1.0)]
        self.fuse_modules = [AttFusion() if attention else _fused(), _fused()]
        if compress:
            self.compression_modules = [FakeCompressor(5.0, stages=True)]


class PointPillarIntermediate:
    """A backbone that fuses inside itself at each scale (``psm`` is the first scale's map,
    ``psm_1`` the second's); each scale's features also feed the next block. With
    ``attention`` the first scale weighs its agents (``AttFusion``)."""

    def __init__(self, *, compress: bool = False, attention: bool = False) -> None:
        self.backbone = _FusingBackbone(compress=compress, attention=attention)

    def __call__(self, tensor: FakeTensor) -> dict[str, Any]:
        features = self.backbone.blocks[0](tensor)
        if hasattr(self.backbone, "compression_modules"):
            features = self.backbone.compression_modules[0](features)
        fused = self.backbone.fuse_modules[0](features)
        features = self.backbone.blocks[1](features)
        return {"psm": fused, "psm_1": self.backbone.fuse_modules[1](features)}


class UnknownModel:
    """A model class the plugin does not know, with the same module names on purpose."""

    def __init__(self) -> None:
        self.backbone = _scaled(1.0)
        self.fusion_net = _fused()


class FakeEngine:
    """What the capture session reads from the plugin's engine: model, config, fusion."""

    fusion = "IntermediateFusionDataset"

    def __init__(self, model: Any, *, extent: list[float] | None = None) -> None:
        self.model = model
        self.config: dict[str, Any] = {
            "fusion": {"core_method": self.fusion, "args": {"proj_first": True}},
            "preprocess": {"cav_lidar_range": extent or [-8.0, -3.0, -3.0, 8.0, 3.0, 1.0]},
        }


def features_for(agent_count: int, time_us: int, *, rows: int = 3, cols: int = 4) -> FakeTensor:
    """A deterministic ``(agents, 2, rows, cols)`` input: agent ``n`` holds ``n + 1`` times a
    ramp over the cells, with the second channel the negative of the first."""
    ramp = np.arange(rows * cols, dtype=np.float64).reshape(rows, cols) + (time_us % 7)
    return FakeTensor([[(n + 1) * ramp, -(n + 1) * ramp] for n in range(agent_count)])
