# SPDX-License-Identifier: Apache-2.0
"""Fusion weights for feature capture: each agent's share in the fusion, cell by cell
(``docs/spec/feature-capture.md``, "Fusion weights").

One more forward hook, on the module that weighs the agents. What it can say depends on how
the model fuses, so each share is named for what it is:

- ``fused_share`` (attentive fusion): the fused value of a cell is a weighted sum of the
  agents' values there, and the share is the agent's weight. The module keeps its weights to
  itself, so they are worked out again from the module's own inputs and its scale, and used
  only when the weighted sum they give is the module's own output.
- ``attention_share`` (CoBEVT): the part of a cell's attention that goes to the agent, in the
  window attention of the last fusion block, read from the attention's own softmax. Residual
  connections and later steps also reach the fused value, so it is not a share of that value.
- ``channel_share`` (F-Cooper): the fusion takes the largest value per channel and has no
  weights. The share is the part of the channels whose fused value is the agent's; a channel
  in which several agents hold the largest value counts for each of them in equal parts.

A model whose fusion is not one of these is reported as "fusion weights not available" with
the reason, and its feature maps are stored as before. Nothing here raises into the forward
pass or returns a value from a hook. The module imports numpy only; as in
``opencood_features``, torch is used through the tensors' own methods, and the class and
attribute names were read from the user's OpenCOOD installation, from which nothing is copied.
"""

from __future__ import annotations

from typing import Any, Callable, NamedTuple

import numpy as np

WEIGHT_SCALE = 1.0 / 255  # a stored byte q is the share q / 255, for every agent and frame
SUM_TOLERANCE = 1e-3  # how far a cell's shares may be from adding up to 1 before rounding
REBUILD_TOLERANCE = 1e-3  # relative to the largest fused value (at least 1)
REASON_LIMIT = 300


class WeightsUnavailable(Exception):
    """This model's fusion has no share per agent that can be read; the message says why."""


class Source(NamedTuple):
    """Where a model's shares come from. ``reduce`` turns one call of ``module`` into a small
    array inside the hook; ``place`` lays that out as ``(agent slots, rows, cols)``."""

    measure: str
    layer: str
    module: Any
    reduce: Callable[[Any, Any, Any], Any]
    place: Callable[[Any, int, int], Any]


def _known(module: Any, class_name: str, where: str) -> Any:
    """``module`` when its class has the name that was read; never a guess."""
    if type(module).__name__ != class_name:
        raise WeightsUnavailable(
            f"{where} is a {type(module).__name__}, not the {class_name} whose weights this "
            "plugin knows how to read"
        )
    return module


# -- attentive fusion ------------------------------------------------------------------------


def _attentive_share(module: Any, inputs: Any, output: Any) -> Any:
    """``(agents, cells)``: the softmax over agents for the query of the first agent, the one
    whose row the fusion keeps. ``inputs`` are query, key and value, ``(cells, agents,
    channels)`` each."""
    query, key, value = (tensor.detach().float() for tensor in inputs)
    scores = (query[:, :1] * key).sum(dim=2) / float(module.sqrt_dim)
    weights = scores.softmax(dim=1)
    fused = output.detach().float()[:, 0]
    rebuilt = (weights[:, :, None] * value).sum(dim=1)
    off = float((rebuilt - fused).abs().max())
    if not off <= REBUILD_TOLERANCE * max(1.0, float(fused.abs().max())):  # also when NaN
        raise ValueError(
            "the weights worked out from the attention's inputs do not give its own output "
            f"(off by up to {off:.3g}), so they are not the weights it used"
        )
    return weights.cpu().numpy().T


def _place_cells(share: Any, rows: int, cols: int) -> Any:
    """Cells are in row order over the map."""
    if share.shape[1] != rows * cols:
        raise ValueError(f"the attention ran over {share.shape[1]} cells, not {rows} x {cols}")
    return share.reshape(share.shape[0], rows, cols)


# -- window attention ------------------------------------------------------------------------


def _window_source(attention: Any, layer: str) -> Source:
    slots, height, width = (int(side) for side in attention.window_size)
    cells = height * width

    def reduce(_module: Any, _inputs: Any, output: Any) -> Any:
        """``(windows, cells of a window, agent slots)``. The softmax gives, per window and
        head, one row of weights per token, a token being a cell of the window in one agent
        slot (slots first, then the window's rows, then its columns). Heads are averaged; the
        weights of one agent slot are added up over the window's cells; and the rows of a
        cell's agent slots are averaged, because the fused map averages over all of them."""
        shape = tuple(int(side) for side in output.shape)
        if len(shape) != 4 or shape[2:] != (slots * cells, slots * cells):
            raise ValueError(f"the attention's weights have the unexpected shape {shape}")
        by_head = output.detach().float().mean(dim=1)
        split = by_head.reshape(shape[0], slots, cells, slots, cells)
        return split.sum(dim=4).mean(dim=1).cpu().numpy()

    def place(share: Any, rows: int, cols: int) -> Any:
        """Windows are in row order over the map, and so are the cells inside a window."""
        down, across = rows // height, cols // width
        if (down * height, across * width) != (rows, cols) or down * across != share.shape[0]:
            raise ValueError(
                f"{share.shape[0]} windows of {height} x {width} do not tile a {rows} x {cols} map"
            )
        grid = share.reshape(down, across, height, width, slots)
        return grid.transpose(4, 0, 2, 1, 3).reshape(slots, rows, cols)

    return Source("attention_share", layer, attention.attend, reduce, place)


# -- maximum over agents ---------------------------------------------------------------------


def _channel_share(_module: Any, inputs: Any, output: Any) -> Any:
    """``(agents, rows, cols)`` from the agents' features ``(agents, channels, rows, cols)``
    and their maximum. A channel no agent's value of which is the output gives NaN, which
    :func:`checked` refuses."""
    holds = inputs[0].detach().float().eq(output.detach().float()).float()
    return (holds / holds.sum(dim=0, keepdim=True)).mean(dim=1).cpu().numpy()


def _place_whole(share: Any, rows: int, cols: int) -> Any:
    if tuple(share.shape[1:]) != (rows, cols):
        raise ValueError(f"the fusion ran on a {share.shape[1]} x {share.shape[2]} map")
    return share


# -- which model has what --------------------------------------------------------------------


def find_source(model: Any) -> Source:
    """The share a known model class has. ``WeightsUnavailable`` for any other fusion."""
    name = type(model).__name__
    if name == "PointPillarIntermediate":
        where = "backbone.fuse_modules.0"  # the scale whose fused map is stored
        first = _known(model.backbone.fuse_modules[0], "AttFusion", where)
        layer = where + ".att"
        attention = _known(first.att, "ScaledDotProductAttention", layer)
        return Source("fused_share", layer, attention, _attentive_share, _place_cells)
    if name == "PointPillarCoBEVT":
        encoder = _known(model.fusion_net, "SwapFusionEncoder", "fusion_net")
        last = len(encoder.layers) - 1
        where = f"fusion_net.layers.{last}"
        block = encoder.layers[last]
        if type(block).__name__ == "SwapFusionBlock":
            raise WeightsUnavailable(
                "the checkpoint config turns the fusion's agent mask off, so attention also "
                "goes to empty agent slots and the agents' shares do not add up to 1"
            )
        _known(block, "SwapFusionBlockMask", where)
        layer = where + ".window_attention.fn"
        attention = _known(block.window_attention.fn, "Attention", layer)
        return _window_source(attention, layer + ".attend")
    if name == "PointPillarFCooper":
        fusion = _known(model.fusion_net, "SpatialFusion", "fusion_net")
        return Source("channel_share", "fusion_net", fusion, _channel_share, _place_whole)
    raise WeightsUnavailable(f"{name} is not a model class whose fusion this plugin knows")


def checked(planes: Any, agent_count: int) -> Any:
    """The first ``agent_count`` slots of ``(slots, rows, cols)``, when they are shares: not
    negative, adding up to 1 in every cell, with nothing in a slot without an agent."""
    if planes.shape[0] < agent_count:
        raise ValueError(f"the fusion weighed {planes.shape[0]} of the {agent_count} agents sent")
    agents = planes[:agent_count].astype(np.float64)
    if not np.isfinite(agents).all() or float(agents.min()) < 0.0:
        raise ValueError("the fusion's weights hold a value that is negative or not a number")
    off = float(np.abs(agents.sum(axis=0) - 1.0).max())
    if off > SUM_TOLERANCE:
        raise ValueError(f"the agents' shares are up to {off:.3g} away from adding up to 1")
    return agents


def quantise_share(plane: Any) -> Any:
    """``uint8`` steps of 1/255 on the fixed range 0 to 1, rounding halves to even."""
    values: Any = np.asarray(plane)
    return np.rint(values.clip(0.0, 1.0) * 255.0).astype(np.uint8)


def missing(reason: str) -> dict[str, Any]:
    """A frame index's ``model.weights`` for a frame stored without shares."""
    text = " ".join(reason.split())[:REASON_LIMIT] or "no reason was given"
    return {"measure": None, "layer": None, "reason": text}


class WeightHook:
    """The hook on the weighing module of one model; keeps one frame's reduced shares."""

    def __init__(self, model: Any) -> None:
        self.source: Source | None = None
        self.reason = ""  # why this model has none; empty when the hook is on
        self._share: Any = None
        self._error = ""
        self._handle: Any = None
        try:
            source = find_source(model)
            self._handle = source.module.register_forward_hook(self._hook)
            self.source = source
        except WeightsUnavailable as exc:
            self.reason = str(exc)
        except Exception as exc:  # noqa: BLE001 - the maps do not depend on the weights
            self.reason = f"the fusion module could not be read ({exc})"

    def _hook(self, module: Any, inputs: Any, output: Any) -> None:
        # Never raises and returns nothing, as the feature hooks.
        try:
            if self.source is not None:
                self._share = self.source.reduce(module, inputs, output)
        except Exception as exc:  # noqa: BLE001 - reported as this frame's reason
            self._error = str(exc) or type(exc).__name__

    def begin(self) -> None:
        self._share, self._error = None, ""

    def take(self, agent_count: int, rows: int, cols: int) -> tuple[Any, dict[str, Any]]:
        """``(shares or None, the frame index's model.weights)`` of the pass since ``begin``.
        Never raises: a frame without shares keeps its maps and says why."""
        if self.source is None:
            return None, missing(self.reason)
        try:
            if self._error:
                raise ValueError(self._error)
            if self._share is None:
                raise ValueError(f"{self.source.layer} did not run in this forward pass")
            planes = checked(self.source.place(self._share, rows, cols), agent_count)
        except Exception as exc:  # noqa: BLE001 - the frame's maps are stored all the same
            return None, missing(str(exc) or type(exc).__name__)
        found = {"measure": self.source.measure, "layer": self.source.layer, "reason": None}
        return planes, found

    def describe(self) -> str:
        """One line for ``plugin.log``."""
        if self.source is None:
            return f"fusion weights not available: {self.reason}"
        return f"fusion weights on: {self.source.measure} from {self.source.layer}"

    def remove(self) -> None:
        if self._handle is not None:
            self._handle.remove()
            self._handle = None
