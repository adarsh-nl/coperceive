# SPDX-License-Identifier: Apache-2.0
"""What the agents of an intermediate-fusion model transmit: measured bytes, and a bit width
(``docs/spec/transmitted-features.md``).

Off unless the model option ``transmit_bits`` is set. Then forward hooks are registered on the
user's own loaded model where an agent's features would leave the agent: the output of the
trained compressor's encoder when the model has one, else the features the fusion receives. For
every agent but the first (the ego, which receives and transmits nothing) the hook writes that
agent's tensor as one record of bytes, and the length of that record is the measured size: it is
counted, never worked out from a shape. With 32 bits the record holds the float32 values and the
model is untouched. With 16, 8, 4 or 2 bits it holds quantised codes, and what the record decodes
to replaces that agent's features in the forward pass, so the boxes are what a receiver of
exactly those bytes would get.

A hook here raises when it cannot do its work, unlike a feature-capture hook: going on would
give boxes or sizes the option does not describe. The frame is then answered with an error.

The module imports numpy only; torch is reached through the tensor's own methods. OpenCOOD is
never imported or copied: the class and attribute names were read from the user's installation
at the commit the zoo design note pins, and a model of any other class is refused by name.
"""

from __future__ import annotations

import struct
from typing import Any, Callable, cast

import numpy as np
from opencood_features import (
    BACKBONE_FUSION_MODELS,
    BACKBONE_OUTPUT_KEY,
    FUSION_NET_MODELS,
)

OPTION = "transmit_bits"
OFF = 0
FLOAT_BITS = 32
BITS = (FLOAT_BITS, 16, 8, 4, 2)
# channels, rows, cols, bits as uint32, then offset and step as float64, little-endian.
HEADER = struct.Struct("<4I2d")
# numpy for the calls whose argument types its stubs leave open to the type checker.
_np = cast(Any, np)


class TransmitUnavailable(Exception):
    """This model has no transmission point the plugin knows; the message says why."""


# -- the record ------------------------------------------------------------------------------


def _pack(codes: Any, bits: int) -> bytes:
    """Whole-number codes at ``bits`` each; below 8 bits the first code of a byte is lowest."""
    if bits == 16:
        return codes.astype("<u2").tobytes()
    small = codes.astype(np.uint8)
    per_byte = 8 // bits
    padded = np.zeros(-(-small.size // per_byte) * per_byte, dtype=np.uint8)
    padded[: small.size] = small
    packed = np.zeros(padded.size // per_byte, dtype=np.uint8)
    for place in range(per_byte):
        packed |= padded[place::per_byte] << (place * bits)
    return packed.tobytes()


def _unpack(body: Any, bits: int, count: int) -> Any:
    if bits == 16:
        return _np.frombuffer(body, dtype="<u2")
    packed = _np.frombuffer(body, dtype=np.uint8)
    per_byte = 8 // bits
    codes = np.empty(packed.size * per_byte, dtype=np.uint8)
    for place in range(per_byte):
        codes[place::per_byte] = (packed >> (place * bits)) & ((1 << bits) - 1)
    return codes[:count]


def encode(tensor: Any, bits: int) -> bytes:
    """One agent's ``(channels, rows, cols)`` features as the record that is counted.

    With fewer than 32 bits: ``step = (max - min) / (2**bits - 1)`` over the tensor and
    ``code = round((value - min) / step)``, halves to even; a constant tensor has step 0.
    """
    values = np.asarray(tensor, dtype="<f4")
    if values.ndim != 3 or values.size == 0:
        raise ValueError(f"expected features (channels, rows, cols), got {values.shape}")
    channels, rows, cols = values.shape
    if bits == FLOAT_BITS:
        return HEADER.pack(channels, rows, cols, bits, 0.0, 0.0) + values.tobytes()
    if not np.isfinite(values).all():
        raise ValueError(
            f"an agent's features hold a value that is not finite, which {bits}-bit codes "
            f"cannot carry; run with {OPTION}={FLOAT_BITS} or without the option"
        )
    wide = values.astype(np.float64).ravel()
    low = float(wide.min())
    step = (float(wide.max()) - low) / ((1 << bits) - 1)
    codes = np.rint((wide - low) / step) if step > 0.0 else np.zeros(wide.shape)
    return HEADER.pack(channels, rows, cols, bits, low, step) + _pack(codes, bits)


def decode(record: bytes) -> Any:
    """The float32 ``(channels, rows, cols)`` features a receiver reads from a record.

    ``value = min + step * code``, within half a step of what was encoded (plus the rounding
    to float32); exactly what was encoded for a 32-bit record.
    """
    channels, rows, cols, bits, low, step = HEADER.unpack_from(record)
    body = memoryview(record)[HEADER.size :]
    if bits == FLOAT_BITS:
        values = _np.frombuffer(body, dtype="<f4")
    else:
        codes = _unpack(body, bits, channels * rows * cols)
        values = (codes.astype(np.float64) * step + low).astype(np.float32)
    return values.reshape(channels, rows, cols)


# -- where a model's agents transmit ---------------------------------------------------------


class Point:
    """One tensor every agent transmits: ``layer`` names the module that computes it.

    ``module`` is hooked: on its output, or with ``before`` on its first input.
    """

    def __init__(self, layer: str, module: Any, before: bool = False) -> None:
        self.layer = layer
        self.module = module
        self.before = before


def _is_module(value: Any) -> bool:
    return callable(getattr(value, "register_forward_hook", None))


def _items(value: Any) -> list[Any]:
    """The modules of a module list; empty for anything else (a missing attribute too)."""
    try:
        items = [value[index] for index in range(len(value))]
    except (TypeError, IndexError, KeyError):
        return []
    return items if all(_is_module(item) for item in items) else []


def transmission_points(model: Any, fusion: str = "") -> list[Point]:
    """Every tensor an agent of this model transmits, in the order the model computes them.

    Raises ``TransmitUnavailable`` for a model whose transmission point was not read, and for
    a known class that lacks the modules its family has: nothing is found by guessing.
    """
    name = type(model).__name__
    if fusion == "EarlyFusionDataset":
        raise TransmitUnavailable(
            f"{name} fuses early: its agents send raw points and no features, so there is no "
            "transmission point to measure or quantise"
        )
    if name in FUSION_NET_MODELS:
        compressor = getattr(model, "naive_compressor", None)
        if compressor is not None:
            encoder = getattr(compressor, "encoder", None)
            if _is_module(encoder):
                return [Point("naive_compressor.encoder", encoder)]
            raise TransmitUnavailable(f"{name}'s compressor has no encoder module to hook")
        for layer in ("shrink_conv", "backbone"):
            module = getattr(model, layer, None)
            if _is_module(module):
                return [Point(layer, module)]
        raise TransmitUnavailable(f"{name} has no backbone module to hook")
    if name in BACKBONE_FUSION_MODELS:
        return _points_per_scale(name, getattr(model, "backbone", None))
    known = ", ".join(FUSION_NET_MODELS + BACKBONE_FUSION_MODELS)
    raise TransmitUnavailable(
        f"{name} is not a model class whose transmission point this plugin knows ({known})"
    )


def _points_per_scale(name: str, backbone: Any) -> list[Point]:
    """One point per backbone scale, for a model that fuses inside its backbone.

    A compressed scale transmits the output of its encoder's last stage (the encoder itself is
    a plain list of stages, which a hook never sees run). An uncompressed one transmits its
    block's output, and there the fusion's input is hooked and not the block: the block's
    output also feeds the next block, and an agent computes its own deeper features from what
    it has, not from what it sent.
    """
    fusions = _items(getattr(backbone, "fuse_modules", None))
    if not fusions or len(_items(getattr(backbone, "blocks", None))) != len(fusions):
        raise TransmitUnavailable(f"{name}'s backbone has no blocks and fuse_modules to hook")
    listed = getattr(backbone, "compression_modules", None)
    compressors = _items(listed)
    if listed is not None and len(listed) != len(compressors):
        raise TransmitUnavailable(f"{name}'s compression_modules are not modules to hook")
    points: list[Point] = []
    for scale, fusion in enumerate(fusions):
        if scale >= len(compressors):
            points.append(Point(f"backbone.blocks.{scale}", fusion, before=True))
            continue
        stages = _items(getattr(compressors[scale], "encoder", None))
        layer = f"backbone.compression_modules.{scale}.encoder"
        if not stages:
            raise TransmitUnavailable(f"{name}'s {layer} has no stages to hook")
        points.append(Point(f"{layer}.{len(stages) - 1}", stages[-1]))
    return points


# -- one run ---------------------------------------------------------------------------------


class TransmitSession:
    """What the worker keeps for a run: the hooks, and the last forward pass's sizes."""

    def __init__(self, log: Callable[[str], None]) -> None:
        self._log = log
        self.bits = OFF
        self.layers: list[str] = []
        self._handles: list[Any] = []
        self._sizes: dict[str, list[int]] = {}
        self._pending: dict[str, Any] = {}

    def configure(self, bits: Any, engine: Any) -> None:
        """Hook the engine's model for ``bits``; ``TransmitUnavailable`` when it cannot be."""
        if type(bits) is not int or bits not in (OFF,) + BITS:
            allowed = ", ".join(str(choice) for choice in (OFF,) + BITS)
            raise TransmitUnavailable(f"option {OPTION}: expected one of {allowed}, got {bits!r}")
        if bits == self.bits:
            return  # a later scene of the same run: the hooks are on the model already
        self.close()
        if bits == OFF:
            return
        try:
            points = transmission_points(
                getattr(engine, "model", None), str(getattr(engine, "fusion", ""))
            )
        except TransmitUnavailable as exc:
            raise TransmitUnavailable(
                f"option {OPTION}={bits}: {exc}. Run this model without the option"
            ) from None
        try:
            for point in points:
                register = (
                    point.module.register_forward_pre_hook(self._before(point.layer))
                    if point.before
                    else point.module.register_forward_hook(self._after(point.layer))
                )
                self._handles.append(register)
        except Exception as exc:  # noqa: BLE001 - the user's torch reports its own error
            self.close()
            raise TransmitUnavailable(
                f"option {OPTION}={bits}: could not register a forward hook: {exc}"
            ) from None
        self.bits, self.layers = bits, [point.layer for point in points]
        self._log(
            f"transmitted features: {type(engine.model).__name__}, measured at "
            f"{', '.join(self.layers)}, {bits} bits a value"
        )

    def close(self) -> None:
        """Remove the hooks (the run ended, or the option is off)."""
        for handle in self._handles:
            handle.remove()
        self._handles = []
        self.bits, self.layers = OFF, []

    def _after(self, layer: str) -> Callable[[Any, Any, Any], Any]:
        def hook(_module: Any, _inputs: Any, output: Any) -> Any:
            if not isinstance(output, dict):
                return self._transmit(layer, output)
            # The backbone returns a mapping that holds the tensor beside its inputs.
            mapping = cast("dict[str, Any]", output)
            received = self._transmit(layer, mapping.get(BACKBONE_OUTPUT_KEY))
            return None if received is None else dict(mapping, **{BACKBONE_OUTPUT_KEY: received})

        return hook

    def _before(self, layer: str) -> Callable[[Any, Any], Any]:
        def hook(_module: Any, inputs: Any) -> Any:
            received = self._transmit(layer, inputs[0] if inputs else None)
            return None if received is None else (received,) + tuple(inputs[1:])

        return hook

    def _transmit(self, layer: str, tensor: Any) -> Any:
        """Write and count the records of every agent but the ego (row 0).

        Returns what the fusion receives, or ``None`` when that is ``tensor`` as it is.
        """
        shape = tuple(int(side) for side in getattr(tensor, "shape", ()))
        if len(shape) != 4 or min(shape) < 1:
            raise ValueError(f"{layer}: expected features (n, channels, rows, cols), got {shape}")
        if layer in self._sizes:
            raise ValueError(f"{layer} ran more than once in one forward pass")
        self._sizes[layer] = []
        if shape[0] == 1:
            return None  # the ego is alone: nothing is transmitted
        rows = tensor[1:].detach().float().cpu().numpy()
        records = [encode(row, self.bits) for row in rows]
        self._sizes[layer] = [len(record) for record in records]
        if self.bits == FLOAT_BITS:
            return None
        received = tensor.clone()
        received[1:] = tensor.new_tensor(_np.stack([decode(record) for record in records]))
        return received

    def begin(self) -> None:
        """Forget the last frame: called before every forward pass."""
        self._sizes, self._pending = {}, {}

    def finish_frame(self, agent_ids: list[str]) -> None:
        """Give the counted sizes to the agents, ``agent_ids`` in the order they were sent to
        the model, the ego first. ``ValueError`` when they cannot be matched."""
        if self.bits == OFF:
            return
        if not agent_ids:
            raise ValueError(
                f"option {OPTION}: two agents share one sweep file, so the transmitted sizes "
                "cannot be matched to agents"
            )
        senders = agent_ids[1:]
        totals = {agent_id: 0 for agent_id in senders}
        for layer in self.layers:
            sizes = self._sizes.get(layer)
            if sizes is None:
                raise ValueError(f"option {OPTION}: {layer} did not run in this forward pass")
            if len(sizes) != len(senders):
                raise ValueError(
                    f"option {OPTION}: the model kept {len(sizes) + 1} of the {len(agent_ids)} "
                    "agents sent, so the transmitted sizes cannot be matched to agents"
                )
            for index, agent_id in enumerate(senders):
                totals[agent_id] += sizes[index]
        self._pending = {
            "transmitted": {
                "bits": self.bits,
                "layers": list(self.layers),
                "receiver": agent_ids[0],
                "agents": totals,
            }
        }

    def result_fields(self) -> dict[str, Any]:
        """The key this frame adds to its ``result``: none unless the option is set."""
        pending, self._pending = self._pending, {}
        return pending
