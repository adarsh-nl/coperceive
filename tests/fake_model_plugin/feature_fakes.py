# SPDX-License-Identifier: Apache-2.0
"""Stand-ins for the feature-capture tests that need no torch: a tensor, a module with
forward hooks, and small models named as the classes the OpenCOOD plugin knows.

Written for these tests from the hook interface alone (``register_forward_hook`` returns a
handle with ``remove``; a hook is called with the module, its inputs and its output). The
layers compute simple arithmetic chosen so that a test can work the planes out by hand;
nothing here comes from OpenCOOD.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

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

    def cpu(self) -> FakeTensor:
        return self

    def numpy(self) -> Any:
        return self.array.astype(np.float32)


class _Handle:
    def __init__(self, hooks: dict[int, Hook], key: int) -> None:
        self._hooks, self._key = hooks, key

    def remove(self) -> None:
        self._hooks.pop(self._key, None)


class FakeModule:
    """A callable layer with forward hooks: ``hooks`` holds the ones registered now."""

    def __init__(self, function: Callable[[Any], Any]) -> None:
        self.function = function
        self.hooks: dict[int, Hook] = {}
        self._next = 0

    def register_forward_hook(self, hook: Hook) -> _Handle:
        self._next += 1
        self.hooks[self._next] = hook
        return _Handle(self.hooks, self._next)

    def __call__(self, value: Any) -> Any:
        output = self.function(value)
        for hook in list(self.hooks.values()):
            replaced = hook(self, (value,), output)
            if replaced is not None:
                output = replaced
        return output


def _scaled(factor: float) -> FakeModule:
    return FakeModule(lambda tensor: FakeTensor(tensor.array * factor))


def _fused() -> FakeModule:
    """One map from all agents: the largest value over the agents, cell by cell."""
    return FakeModule(lambda tensor: FakeTensor(tensor.array.max(axis=0, keepdims=True)))


class PointPillarCoBEVT:
    """A backbone, optionally a shrink layer (x2) and a compressor (x3), then a fusion."""

    def __init__(self, *, shrink: bool = True, compress: bool = True) -> None:
        self.backbone = FakeModule(lambda tensor: {"spatial_features_2d": tensor})
        if shrink:
            self.shrink_conv = _scaled(2.0)
        if compress:
            self.naive_compressor = _scaled(3.0)
        self.fusion_net = _fused()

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
    def __init__(self, *, compress: bool) -> None:
        self.blocks = [_scaled(2.0), _scaled(1.0)]
        self.fuse_modules = [_fused(), _fused()]
        if compress:
            self.compression_modules = [_scaled(5.0)]


class PointPillarIntermediate:
    """A backbone that fuses inside itself at each scale; the first scale is what counts."""

    def __init__(self, *, compress: bool = False) -> None:
        self.backbone = _FusingBackbone(compress=compress)

    def __call__(self, tensor: FakeTensor) -> dict[str, Any]:
        features = self.backbone.blocks[0](tensor)
        if hasattr(self.backbone, "compression_modules"):
            features = self.backbone.compression_modules[0](features)
        return {"psm": self.backbone.fuse_modules[0](features)}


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
