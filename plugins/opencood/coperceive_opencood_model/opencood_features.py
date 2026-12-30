# SPDX-License-Identifier: Apache-2.0
"""Feature capture for the OpenCOOD plugin: forward hooks, the channel reduction and the
``coperceive-features`` writer (``docs/spec/feature-capture.md``).

Nothing is captured unless ``configure`` asks for it. When it does, two forward hooks are
registered on the user's own loaded model: one on the module whose output is the per-agent
bird's-eye-view features the fusion step receives, one on the module whose output is the fused
features. Each hook reduces its tensor over channels at once (``mean_abs``) and keeps only
that plane, so no raw feature tensor is held or written. After the frame's forward pass the
planes are quantised to ``uint8`` and written as one planes file and one JSON index per
frame, the index last, so a frame is on disk whole or not at all. A parent that reads format
version 2 also gets each agent's share in the fusion, where the model has one
(``opencood_weights``).

The module imports numpy only. torch is never imported here: the hooks use the tensor's own
methods. OpenCOOD is never imported or copied: the model classes and attribute names below
were read from the user's OpenCOOD installation at the commit the zoo design note pins, and a
model of any other class is reported as "capture not available" with the reason.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
from typing import Any, Callable, cast

import numpy as np
import opencood_weights as fusion_weights

FORMAT = "coperceive-features"
FORMAT_VERSION = 2  # the highest written; a frame without a ``model.weights`` is version 1
REDUCTION = "mean_abs"
DTYPE = "uint8"
LEVELS = 255
MAX_PLANE_SIDE = 4096
MAX_PLANE_CELLS = 1 << 20
FEATURES_DIR = "features"
INDEX_SUFFIX = ".features.json"
PLANES_SUFFIX = ".features.bin"
REASON_LIMIT = 300
POSE_KEYS = ("qw", "qx", "qy", "qz", "tx", "ty", "tz")

# Model classes whose forward pass was read (see the module docstring). In the first family
# the per-agent features leave ``backbone``, then ``shrink_conv`` and ``naive_compressor``
# when the model has them, and ``fusion_net`` returns the fused map. In the second the
# backbone fuses inside itself at every scale; the first scale is captured.
FUSION_NET_MODELS = ("PointPillarCoBEVT", "PointPillarFCooper")
BACKBONE_FUSION_MODELS = ("PointPillarIntermediate",)
BACKBONE_OUTPUT_KEY = "spatial_features_2d"


class CaptureUnavailable(Exception):
    """This model or checkpoint config cannot be captured; the message says why."""


def _mapping(value: Any) -> dict[str, Any]:
    """``value`` when it is a mapping, else an empty one."""
    return cast("dict[str, Any]", value) if isinstance(value, dict) else {}


def _why(exc: OSError) -> str:
    """An operating-system error without the path it names (reasons end up in run.json)."""
    return exc.strerror or type(exc).__name__


def _is_module(value: Any) -> bool:
    return callable(getattr(value, "register_forward_hook", None))


def _first(modules: Any) -> Any:
    """The first module of a module list, or ``None``."""
    try:
        first = modules[0] if len(modules) > 0 else None
    except (TypeError, IndexError, KeyError):
        return None
    return first if _is_module(first) else None


def find_modules(model: Any, fusion: str = "") -> tuple[str, Any, str, Any]:
    """``(agent layer, its module, fused layer, its module)`` of a known model class.

    Raises ``CaptureUnavailable`` for any other class, and for a known class that lacks the
    modules its family has: nothing is found by guessing at attribute names.
    """
    name = type(model).__name__
    if fusion == "EarlyFusionDataset":
        raise CaptureUnavailable(
            "early fusion merges the agents' sweeps before the network, so there are no "
            "per-agent feature maps"
        )
    if name in FUSION_NET_MODELS:
        fused = getattr(model, "fusion_net", None)
        for layer in ("naive_compressor", "shrink_conv", "backbone"):
            module = getattr(model, layer, None)
            if _is_module(module) and _is_module(fused):
                return layer, module, "fusion_net", fused
        raise CaptureUnavailable(f"{name} has no backbone and fusion_net modules to hook")
    if name in BACKBONE_FUSION_MODELS:
        backbone = getattr(model, "backbone", None)
        fused = _first(getattr(backbone, "fuse_modules", None))
        for layer in ("compression_modules", "blocks"):
            module = _first(getattr(backbone, layer, None))
            if module is not None and fused is not None:
                return f"backbone.{layer}.0", module, "backbone.fuse_modules.0", fused
        raise CaptureUnavailable(f"{name}'s backbone has no blocks and fuse_modules to hook")
    known = ", ".join(FUSION_NET_MODELS + BACKBONE_FUSION_MODELS)
    raise CaptureUnavailable(
        f"{name} is not a model class whose feature modules this plugin knows ({known})"
    )


def grid_from_config(config: Any) -> dict[str, list[float]]:
    """The rectangle every plane covers, in the fused agent's schema body frame.

    The checkpoint config's ``preprocess.cav_lidar_range`` is ``[x_min, y_min, z_min, x_max,
    y_max, z_max]`` in OpenCOOD's left-handed lidar frame, where a plane's row index grows
    with y and its column index with x. A point of that frame is ``(x, -y, z)`` in the schema
    body frame (the inverse ADR 0012 reflection, as for boxes), so the row edge points to -y.
    """
    if not isinstance(config, dict):
        raise CaptureUnavailable("the engine keeps no checkpoint config to read the grid from")
    config = _mapping(config)
    args = _mapping(_mapping(config.get("fusion")).get("args"))
    if not args.get("proj_first", True):  # an absent key means true
        raise CaptureUnavailable(
            "the checkpoint config sets fusion.args.proj_first to false, so each agent's "
            "features are in its own frame, which this version does not place"
        )
    extent = _mapping(config.get("preprocess")).get("cav_lidar_range")
    try:
        values = [float(value) for value in extent or ()]
    except (TypeError, ValueError):
        values = []
    if len(values) != 6 or not all(math.isfinite(value) for value in values):
        raise CaptureUnavailable("the checkpoint config has no six-number cav_lidar_range")
    x_min, y_min, z_min, x_max, y_max, z_max = values
    if x_max <= x_min or y_max <= y_min or z_max < z_min:
        raise CaptureUnavailable("the checkpoint config's cav_lidar_range is empty")
    return {
        "corner_xy_m": [x_min, -y_min],
        "col_edge_xy_m": [x_max - x_min, 0.0],
        "row_edge_xy_m": [0.0, -(y_max - y_min)],
        "z_range_m": [z_min, z_max],
    }


def reduce_channels(output: Any) -> Any:
    """``mean_abs``: the mean over channels of the absolute value, one plane per first index.

    ``output`` is a 4-D tensor ``(n, channels, rows, cols)``, or the backbone's output
    mapping that holds one. Returns a float32 numpy array ``(n, rows, cols)`` on the CPU.
    """
    if isinstance(output, dict):
        output = _mapping(output).get(BACKBONE_OUTPUT_KEY)
    shape = tuple(int(side) for side in getattr(output, "shape", ()))
    if len(shape) != 4 or min(shape) < 1:
        raise ValueError(f"expected a 4-D feature tensor (n, channels, rows, cols), got {shape}")
    if max(shape[2:]) > MAX_PLANE_SIDE or shape[2] * shape[3] > MAX_PLANE_CELLS:
        raise ValueError(f"a {shape[2]} x {shape[3]} plane is over the format's size limit")
    return output.detach().float().abs().mean(dim=1).cpu().numpy()


def quantise(plane: Any) -> tuple[Any, float, int]:
    """``(uint8 plane, scale, non_finite)`` with ``value ~ scale * q`` and ``q`` in 0..255.

    ``scale`` is the plane's largest finite value over 255, so the largest value maps to 255
    and the error is at most ``scale / 2``. A value that is not finite is stored as 0 and
    counted, a value below 0 is stored as 0, and a plane without a positive value is all zeros
    with scale 0.
    """
    values = np.array(plane, dtype=np.float64)  # a copy: the two lines below change it
    finite = np.isfinite(values)
    non_finite = int(values.size - int(finite.sum()))
    values[~finite] = 0.0
    values[values < 0.0] = 0.0
    peak = float(values.max()) if values.size else 0.0
    if peak <= 0.0:
        return np.zeros(values.shape, dtype=np.uint8), 0.0, non_finite
    scale = peak / LEVELS  # so no value is above 255 steps and nothing needs clipping
    return np.rint(values / scale).astype(np.uint8), scale, non_finite


def frame_documents(
    *,
    scene_id: str,
    time_us: int,
    agent_ids: list[str],
    agent_planes: Any,
    fused_plane: Any,
    grid: dict[str, Any],
    model: dict[str, Any],
    shares: Any = None,
) -> tuple[bytes, bytes]:
    """``(index bytes, planes bytes)`` of one frame; nothing is written here.

    A ``model`` with a ``weights`` object makes a version 2 frame: ``shares``, one plane per
    agent on the fixed range 0 to 1, then follow the fused plane (``None`` when the object
    says why there are none). Without it the frame is version 1.
    """
    chunks: list[bytes] = []
    planes: list[dict[str, Any]] = []
    pairs: list[tuple[Any, Any]] = [(name, agent_planes[i]) for i, name in enumerate(agent_ids)]
    for agent_id, plane in pairs + [(None, fused_plane)]:
        quantised, scale, non_finite = quantise(plane)
        chunks.append(quantised.tobytes())
        planes.append(
            {
                "kind": "fused" if agent_id is None else "agent",
                "agent_id": agent_id,
                "rows": int(quantised.shape[0]),
                "cols": int(quantised.shape[1]),
                "scale": scale,
                "non_finite": non_finite,
            }
        )
    for i, agent_id in enumerate(agent_ids):
        if shares is None:
            break
        quantised = fusion_weights.quantise_share(shares[i])
        chunks.append(quantised.tobytes())
        planes.append(
            {
                "kind": "weight",
                "agent_id": agent_id,
                "rows": int(quantised.shape[0]),
                "cols": int(quantised.shape[1]),
                "scale": fusion_weights.WEIGHT_SCALE,
                "non_finite": 0,
            }
        )
    payload = b"".join(chunks)
    index = {
        "format": FORMAT,
        "format_version": FORMAT_VERSION if "weights" in model else 1,
        "scene_id": scene_id,
        "time_us": int(time_us),
        "reduction": REDUCTION,
        "dtype": DTYPE,
        "planes_file": f"{int(time_us)}{PLANES_SUFFIX}",
        "planes_bytes": len(payload),
        "planes_sha256": hashlib.sha256(payload).hexdigest(),
        "model": model,
        "grid": grid,
        "planes": planes,
    }
    text = json.dumps(index, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return text.encode("utf-8") + b"\n", payload


def write_atomic(path: str, data: bytes) -> None:
    """Write ``data`` under a temporary name, then rename: the file is whole or absent."""
    temporary = path + ".part"
    with open(temporary, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


class ModelHooks:
    """Two forward hooks on one model, and a third for the fusion weights when they are asked
    for; holds only the reduced planes of the last pass."""

    def __init__(self, model: Any, fusion: str = "", *, weights: bool = False) -> None:
        self.model_class = type(model).__name__
        self.agent_layer, agent_module, self.fused_layer, fused_module = find_modules(model, fusion)
        self._planes: dict[str, Any] = {}
        self._error = ""
        self._handles: list[Any] = []
        self.weights: fusion_weights.WeightHook | None = None
        try:
            for kind, module in (("agent", agent_module), ("fused", fused_module)):
                self._handles.append(module.register_forward_hook(self._hook(kind)))
        except Exception as exc:  # noqa: BLE001 - the user's torch reports its own error
            self.remove()
            raise CaptureUnavailable(f"could not register a forward hook: {exc}") from None
        self.weights = fusion_weights.WeightHook(model) if weights else None

    def _hook(self, kind: str) -> Callable[[Any, Any, Any], None]:
        def hook(_module: Any, _inputs: Any, output: Any) -> None:
            # Never raises and returns nothing: the model's own output and the frame's boxes
            # are untouched whatever happens here.
            try:
                self._planes[kind] = reduce_channels(output)
            except Exception as exc:  # noqa: BLE001 - reported as the reason capture stopped
                self._error = str(exc) or type(exc).__name__

        return hook

    def begin(self) -> None:
        self._planes = {}
        self._error = ""
        if self.weights is not None:
            self.weights.begin()

    def take(self, agent_count: int) -> tuple[Any, Any]:
        """``(agent planes, fused plane)`` of the pass since ``begin``; ValueError says why not."""
        if self._error:
            raise ValueError(self._error)
        if "agent" not in self._planes or "fused" not in self._planes:
            raise ValueError("the hooked modules did not run in this forward pass")
        agents, fused = self._planes["agent"], self._planes["fused"]
        if agents.shape[0] != agent_count:
            raise ValueError(
                f"the model kept {agents.shape[0]} of the {agent_count} agents sent, so its "
                "feature rows cannot be matched to agents"
            )
        if fused.shape[0] != 1:
            raise ValueError(f"expected one fused map, got {fused.shape[0]}")
        return agents, fused[0]

    def remove(self) -> None:
        for handle in self._handles:
            handle.remove()
        self._handles = []
        if self.weights is not None:
            self.weights.remove()


class CaptureSession:
    """What the worker keeps for a run: the hooks, the bytes left and why capture ended.

    ``state`` is ``off`` (not asked), ``on``, ``unavailable`` (this model cannot be
    captured), ``budget`` (the byte budget was reached) or ``failed`` (anything else that
    ended capture). Every state but ``on`` leaves no hook on the model.
    """

    def __init__(self, log: Callable[[str], None]) -> None:
        self._log = log
        self.state = "off"
        self.reason = ""
        self.remaining = 0
        self._hooks: ModelHooks | None = None
        self._grid: dict[str, Any] = {}
        self._directory = ""
        self._scene_id = ""
        self._pending: dict[str, Any] = {}

    def _report(self) -> dict[str, Any]:
        return {"features": {"state": self.state, "reason": self.reason}}

    def _end(self, state: str, reason: str) -> None:
        self.state, self.reason = state, " ".join(reason.split())[:REASON_LIMIT]
        self.close()
        self._log(f"feature capture {state}: {self.reason}")

    def close(self) -> None:
        """Remove the hooks (the run ended, capture stopped or was not asked for again)."""
        if self._hooks is not None:
            self._hooks.remove()
            self._hooks = None

    def configure(self, message: dict[str, Any], engine: Any, model: str) -> Any:
        """Apply ``configure.capture``; the ``capture`` value for ``configured`` or ``None``."""
        request = _mapping(message.get("capture"))
        if not isinstance(request.get("features"), dict):
            self.close()
            self.state, self.reason = "off", ""
            return None
        asked = _mapping(request["features"])
        budget = asked.get("max_bytes")
        version = asked.get("format_version")  # absent from a parent that reads version 1 only
        self.remaining = budget if isinstance(budget, int) and budget > 0 else 0
        self._scene_id = str(message.get("scene_id") or "")
        work_dir = str(message.get("work_dir") or "")
        self._directory = os.path.join(work_dir, "artifacts", model, FEATURES_DIR, self._scene_id)
        if self.state in ("off", "on") and self._hooks is None:
            try:
                self._grid = grid_from_config(getattr(engine, "config", None))
                fusion = str(getattr(engine, "fusion", ""))
                weights = isinstance(version, int) and version >= FORMAT_VERSION
                hooks = ModelHooks(getattr(engine, "model", None), fusion, weights=weights)
            except CaptureUnavailable as exc:
                self._end("unavailable", str(exc))
            else:
                self._hooks, self.state, self.reason = hooks, "on", ""
                self._log(
                    f"feature capture on: {hooks.model_class}, per-agent features from "
                    f"{hooks.agent_layer}, fused from {hooks.fused_layer}"
                )
                if hooks.weights is not None:
                    self._log(hooks.weights.describe())
        if self.state == "on":
            try:
                os.makedirs(self._directory, exist_ok=True)
            except OSError as exc:
                self._end("failed", f"cannot create the folder for feature files ({_why(exc)})")
        return self._report()

    def begin(self) -> None:
        """Forget the last frame: called before every forward pass."""
        self._pending = {}
        if self._hooks is not None:
            self._hooks.begin()

    def finish_frame(self, time_us: int, agent_ids: list[str], frame_agent: str, pose: Any) -> None:
        """Write the frame's two files, or end capture and remember why."""
        hooks = self._hooks
        if self.state != "on" or hooks is None:
            return
        try:
            if not agent_ids:
                raise ValueError("the agents of this frame could not be listed in sending order")
            agent_planes, fused_plane = hooks.take(len(agent_ids))
            placed = {key: float(pose[key]) for key in POSE_KEYS}
            grid = dict(self._grid, frame="body", agent_id=frame_agent, world_from_body=placed)
            model: dict[str, Any] = {
                "class": hooks.model_class,
                "agent_layer": hooks.agent_layer,
                "fused_layer": hooks.fused_layer,
            }
            shares: Any = None
            if hooks.weights is not None:
                shares, model["weights"] = hooks.weights.take(len(agent_ids), *fused_plane.shape)
            index, planes = frame_documents(
                scene_id=self._scene_id,
                time_us=time_us,
                agent_ids=agent_ids,
                agent_planes=agent_planes,
                fused_plane=fused_plane,
                grid=grid,
                model=model,
                shares=shares,
            )
        except ValueError as exc:
            self._end("failed", str(exc))
        except Exception as exc:  # noqa: BLE001 - capture ends; the frame's boxes still go out
            self._end("failed", f"the frame's pose or planes are not usable ({exc})")
        else:
            needed = len(index) + len(planes)
            if needed > self.remaining:
                left = self.remaining
                self._end("budget", f"the frame at {time_us} us needs {needed} bytes, {left} left")
            else:
                names = [f"{int(time_us)}{PLANES_SUFFIX}", f"{int(time_us)}{INDEX_SUFFIX}"]
                try:
                    write_atomic(os.path.join(self._directory, names[0]), planes)
                    write_atomic(os.path.join(self._directory, names[1]), index)
                except OSError as exc:
                    self._end("failed", f"cannot write the frame's files ({_why(exc)})")
                else:
                    self.remaining -= needed
                    self._pending = {"artifacts": names}
                    return
        self._pending = {"capture": self._report()}

    def result_fields(self) -> dict[str, Any]:
        """The keys this frame adds to its ``result``: none unless capture did something."""
        pending, self._pending = self._pending, {}
        return pending
