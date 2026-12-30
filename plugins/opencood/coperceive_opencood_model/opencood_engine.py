# SPDX-License-Identifier: Apache-2.0
# torch and OpenCOOD are optional, untyped dependencies imported at run time, so their names
# and members are unknown to pyright; the plugin is outside the project's pyright include and the
# pre-push hook checks changed files directly.
# pyright: reportMissingImports=false, reportUnknownMemberType=false, reportUnknownVariableType=false
# pyright: reportUnknownArgumentType=false, reportUnknownParameterType=false, reportUnknownLambdaType=false
# pyright: reportMissingParameterType=false, reportMissingTypeArgument=false
"""The thin OpenCOOD seam: load the checkpoint's own config, run its own inference pipeline.

Everything OpenCOOD-specific lives in this module, which is imported lazily by the worker and
exercised in CI through ``tests/fake_opencood`` (a stand-in package with the same small
surface). Nothing from OpenCOOD is vendored: the code calls its public entry points, as
``opencood/tools/inference.py`` does, and feeds them a dataset-backed pipeline whose raw data
we provide for the current frame:

- the checkpoint's ``config.yaml`` is parsed by ``opencood_config`` as data (a safe loader
  that reads the numpy/tuple tags a training run's ``yaml.dump`` writes) and its
  ``yaml_parser`` (e.g. ``load_point_pillar_params``) is looked up by name in
  ``opencood.hypes_yaml.yaml_utils``. Upstream's own ``load_yaml`` uses PyYAML's full loader and
  ``eval``, which run code from the file, so it is only used with ``trust_checkpoint_pickle``;
- ``opencood.tools.train_utils.create_model(config)`` builds the model; the weights are read
  here with ``torch.load`` because a user-supplied checkpoint file has no fixed name;
- the dataset class named by ``config['fusion']['core_method']`` is instantiated with its own
  ``__init__`` (a real one) and only ``retrieve_base_data`` is overridden to return the CAV
  dicts ``batch.build_base_data`` built, so its existing preprocessing, collation and
  post-processing run unmodified;
- ``dataset.collate_batch_test`` / ``model(batch['ego'])`` / ``dataset.post_process`` are the
  same three calls OpenCOOD's own inference loop makes.

The injected CAV dicts are converted to the types the real dataset uses: ``lidar_np`` is a
float32 ``(n, 4)`` ndarray (as upstream ``pcd_utils.pcd_to_np`` returns) and the three 4×4
matrices are float64 ndarrays (as ``x_to_world``/``np.eye`` produce); lists fail the
dataset's first ``lidar_np.shape``/``shuffle_points`` call.

Weight loading is strict by default: a state dict whose keys do not match the model exactly
raises an EngineError naming the manifest option ``allow_partial_weights`` (only then is a
non-strict retry allowed and logged). The ``weights_only=True`` safe unpickler is tried
first, and only on torch >= 2.6.0 (CVE-2025-32434: older torch runs code through it); the
legacy pickle loader, which executes code embedded in a user-supplied checkpoint, runs only
with ``trust_checkpoint_pickle=true`` and its use is logged.

Priors sent with every frame are the CoBEVT/V2XSet-era defaults, because schema 1 stores no
speeds or asynchronous delays: ``ego_speed = 0.0``, ``time_delay = 0.0`` and an identity
``spatial_correction_matrix``. Evaluation is therefore noise-free, unless the run applies a
fault spec: the parent then sends faulted poses and sweeps, and the worker sets each CAV's
``time_delay`` to the delay the parent reports (``opencood_faults``); the correction stays
the identity. The checkpoint config's
top-level ``wild_setting`` block (OpenCOOD's asynchronous-delay and localisation-noise
settings) is read **only to record what the checkpoint was trained with**
(``trained_with_noise``, reported in ``configured`` and kept in the run's provenance); it is
never applied. The dataset's own ``__init__`` may copy the block into attributes, but upstream
uses them only in ``retrieve_base_data`` (delay and localisation noise), which is overridden,
so the block itself never delays or moves anything. Keys absent
from the recorded block mean unknown, not "off". A model whose forward pass itself reads the
delay or the correction (V2X-ViT) is given those same values: no delay (or a fault spec's),
and the identity.

Ground truth is never fetched: ``params['vehicles']`` is empty, so the label generation that
the dataset runs on a test item yields empty targets. ``COM_RANGE``, ``max_cav`` and the box
order come from the OpenCOOD environment and the checkpoint config, never from constants
here. What is *not* verified without the cluster: the archive's contents, the OpenCOOD commit
in the user's conda environment, and the numeric boxes. They are cluster checks in
``docs/models/opencood.md``.
"""

from __future__ import annotations

import collections.abc
import copy
import hashlib
import importlib
import importlib.util
import json
import os
import re
import shutil
import tempfile
from collections.abc import Callable
from typing import Any, Dict, cast

import numpy as np
from opencood_convert import ConvertError, boxes_from_opencood

SUPPORTED_FUSION = ("IntermediateFusionDataset", "EarlyFusionDataset")
# OpenCOOD's post-processor whose predictions are bird's-eye rectangles, not 3D boxes.
FLAT_BOX_POSTPROCESSOR = "BevPostprocessor"


class EngineError(RuntimeError):
    """OpenCOOD is missing or does not expose the API this seam drives, or the config is not one."""


# The ``wild_setting`` keys recorded as ``trained_with_noise`` and the kind each must be; any
# other key, or a value of another kind, is left out rather than guessed at.
_NOISE_KEYS = (
    ("async", "bool"),
    ("async_mode", "str"),
    ("async_overhead", "number"),
    ("loc_err", "bool"),
    ("xyz_std", "float"),
    ("ryp_std", "float"),
    ("seed", "int"),
)


def _noise_value(value: Any, kind: str) -> Any:
    """``value`` as a plain JSON scalar of ``kind`` (numpy scalars coerced), else ``None``."""
    if isinstance(value, (bool, np.bool_)):
        return bool(value) if kind == "bool" else None
    if kind == "bool":
        return None
    if kind == "str":
        return str(value) if isinstance(value, str) else None
    if isinstance(value, (int, np.integer)):
        if kind == "float":
            return float(value)  # YAML reads ``xyz_std: 0`` as an int; OpenCOOD uses it as a number
        return int(value) if kind in ("int", "number") else None
    if isinstance(value, (float, np.floating)):
        number = float(value)
        if (
            kind not in ("float", "number")
            or number != number
            or number
            in (
                float("inf"),
                float("-inf"),
            )
        ):
            return None  # NaN/inf have no JSON spelling
        return number
    return None


def trained_with_noise(config: Any) -> dict[str, Any] | None:
    """What noise the checkpoint config says the model was trained with; never applied here.

    Reads the config's own top-level ``wild_setting`` mapping and keeps only the allow-listed
    keys that are present with a value of the expected kind (``async``/``loc_err`` bool,
    ``async_mode`` str, ``async_overhead`` int or float, ``xyz_std``/``ryp_std`` float (a whole
    number becomes a float),
    ``seed`` int), as plain Python values. ``None`` when the config or its ``wild_setting`` is
    not a mapping or has none: the training noise is then unknown. Absent keys mean unknown.
    """
    if not isinstance(config, collections.abc.Mapping):
        return None
    setting = config.get("wild_setting")
    if not isinstance(setting, collections.abc.Mapping):
        return None
    recorded: dict[str, Any] = {}
    for key, kind in _NOISE_KEYS:
        if key in setting:
            value = _noise_value(setting[key], kind)
            if value is not None:
                recorded[key] = value
    return recorded


# What ``plugin.log`` prints for a config that names no model.
MODEL_NAME_UNKNOWN = "unknown (no model.core_method)"
_PLAIN_MODEL_NAME = re.compile(r"[A-Za-z0-9_]{1,80}")


def model_name(config: Any) -> str:
    """The model the checkpoint config names (``model.core_method``), for ``plugin.log``.

    It is the module ``create_model`` imports, so it says which architecture was loaded
    whatever model key the run was started under. A name that is not a plain identifier of
    at most 80 characters is written as a JSON string of its first 80 characters (quoted,
    line breaks escaped), so a config cannot add fields or lines to the log or make the line
    long; a config without the key gives ``MODEL_NAME_UNKNOWN``. Only recorded: nothing is
    loaded or refused because of it.
    """
    if not isinstance(config, collections.abc.Mapping):
        return MODEL_NAME_UNKNOWN
    model = config.get("model")
    if not isinstance(model, collections.abc.Mapping):
        return MODEL_NAME_UNKNOWN
    name = model.get("core_method")
    if not isinstance(name, str) or not name:
        return MODEL_NAME_UNKNOWN
    if _PLAIN_MODEL_NAME.fullmatch(name):
        return str(name)
    return json.dumps(str(name)[:80])


def _module(name: str):
    try:
        return importlib.import_module(name)
    except Exception as exc:  # noqa: BLE001 - the user's environment reports its own errors
        raise EngineError(f"cannot import {name} from this interpreter: {exc}") from None


def _metadata_version(distribution: str) -> str:
    try:
        from importlib import metadata
    except ImportError:  # pragma: no cover - Python 3.7 has no importlib.metadata
        return ""
    try:
        return str(metadata.version(distribution))
    except Exception:  # noqa: BLE001 - not installed as a distribution
        return ""


def opencood_environment() -> dict[str, str]:
    """Cheap (import-free) OpenCOOD facts for ``hello.environment``: version and package path."""
    try:
        spec = importlib.util.find_spec("opencood")
    except Exception:  # noqa: BLE001 - a broken checkout is a fact to report, not a crash
        spec = None
    if spec is None:
        return {"opencood": "not-installed"}
    environment = {"opencood": _metadata_version("opencood") or "unknown-version"}
    origin = spec.origin or ""
    if origin and origin.endswith("__init__.py"):
        environment["opencood_path"] = os.path.dirname(origin)
    elif origin:
        environment["opencood_path"] = origin
    return environment


def torch_environment() -> dict[str, str]:
    """``torch`` version and GPU name for ``hello.environment``; absent/broken is reported."""
    try:
        import torch  # noqa: PLC0415 - the OpenCOOD environment provides it, lazily
    except Exception:  # noqa: BLE001 - absent or broken torch is a fact to report
        return {"torch": "absent"}
    environment = {"torch": str(torch.__version__)}
    try:
        if torch.cuda.is_available():
            environment["gpu"] = str(torch.cuda.get_device_name(0))
            environment["cuda"] = str(torch.version.cuda)
    except Exception:  # noqa: BLE001 - a broken CUDA stack is a fact to report
        pass
    return environment


def frame_seed(scene_id: str, time_us: int) -> int:
    """A stable per-frame seed: two passes over one frame shuffle points the same way.

    OpenCOOD's dataset calls ``shuffle_points`` before voxelisation, so two ``model check``
    passes over one scene would otherwise see different point order and could differ box for
    box. Seeding numpy/torch from ``(scene_id, time_us)`` makes a rerun of the same frame
    repeat the shuffle; CUDA kernel determinism is a separate, unverified question
    (docs/models/opencood.md).
    """
    material = f"{scene_id}|{int(time_us)}".encode()
    return int.from_bytes(hashlib.blake2s(material).digest()[:4], "little")


def _order_of(config: dict[str, object]) -> str:
    postprocess = config.get("postprocess")
    if not isinstance(postprocess, dict):
        raise EngineError("the checkpoint config has no postprocess section")
    order = postprocess.get("order")
    if order not in ("lwh", "hwl"):
        raise EngineError(f"the checkpoint config's postprocess.order is {order!r}, not lwh/hwl")
    return str(order)


def _fusion_of(config: dict[str, object]) -> str:
    fusion = config.get("fusion")
    if not isinstance(fusion, dict):
        raise EngineError("the checkpoint config has no fusion section")
    method = fusion.get("core_method")
    if method not in SUPPORTED_FUSION:
        raise EngineError(
            f"fusion {method!r} is not supported by this plugin yet; supported: "
            + ", ".join(SUPPORTED_FUSION)
        )
    return str(method)


def _refuse_flat_boxes(config: dict[str, object]) -> None:
    """Refuse a config whose post-processor returns bird's-eye rectangles (PIXOR's does).

    Such a prediction has four ``(x, y)`` corners: no vertical position and no height. A box
    here is three-dimensional, and the missing values are not made up. Without this check the
    run would start and stop at its first frame with a box, after the wait for a GPU.
    """
    postprocess = config.get("postprocess")
    method = postprocess.get("core_method") if isinstance(postprocess, dict) else None
    if method == FLAT_BOX_POSTPROCESSOR:
        raise EngineError(
            f"the checkpoint config's postprocess.core_method is {method}: this model (for "
            "example PIXOR) predicts bird's-eye rectangles without a height or a vertical "
            "position, and predictions here are 3D boxes, so this plugin does not run it. Use "
            "a checkpoint that predicts 3D boxes"
        )


CONFIG_LOADER_SAFE = "safe"
CONFIG_LOADER_TRUSTED = "opencood load_yaml (trusted)"


def _read_config(
    yaml_utils: Any,
    config_path: str,
    *,
    trust: bool,
    log: Callable[[str], None],
    overrides: list | None = None,
) -> tuple[object, str, list]:
    """The checkpoint config as data, which loader read it (for ``plugin.log``) and the
    config overrides as checked (``[{path, base, value}]``).

    ``opencood_config`` reads it without running anything it names. Upstream's ``load_yaml``
    (PyYAML's full loader + ``eval(yaml_parser)``, i.e. code from the archive) is used only
    when that safe reader refuses the file *and* ``trust_checkpoint_pickle`` is set; without
    the option the refusal is an error naming it, raised before any weights are read. Config
    overrides are set before the parser runs, which only the safe reader allows, so a run
    with overrides never falls back to upstream's loader.
    """
    # Imported here: it needs PyYAML, and `hello` must work in an environment without it.
    import opencood_config  # noqa: PLC0415

    try:
        loaded, rows = opencood_config.read_with_overrides(config_path, yaml_utils, overrides or [])
        return loaded, CONFIG_LOADER_SAFE, rows
    except opencood_config.ConfigRefused as refused:
        if overrides:
            raise EngineError(
                f"the checkpoint config {config_path} {refused}. Config overrides are set "
                "before the config's parser runs, which only this plugin's safe reader can "
                "do; run this checkpoint without config overrides"
            ) from None
        if not trust:
            raise EngineError(
                f"the checkpoint config {config_path} {refused}. OpenCOOD's own load_yaml would "
                "run that as code; pass --option trust_checkpoint_pickle=true only if you trust "
                "this checkpoint"
            ) from None
        log(
            f"the checkpoint config {refused}; reading it with OpenCOOD's own load_yaml, which "
            "runs code the file names (trust_checkpoint_pickle=true)"
        )
    except Exception as exc:  # noqa: BLE001 - a bad file or the parser's own error
        raise EngineError(f"cannot read the checkpoint config {config_path}: {exc}") from None
    try:
        return yaml_utils.load_yaml(config_path), CONFIG_LOADER_TRUSTED, []
    except Exception as exc:  # noqa: BLE001 - the user's parser reports its own error
        raise EngineError(f"cannot read the checkpoint config {config_path}: {exc}") from None


# torch.load(weights_only=True) is a safety boundary only from torch 2.6.0: CVE-2025-32434
# (GHSA-53q9-r3pm-6pq6) lets a crafted checkpoint run code through it on torch <= 2.5.1, and
# torch before 1.13 has no weights_only argument at all.
SAFE_WEIGHTS_ONLY_TORCH = (2, 6, 0)
# A PEP 440 version (the public grammar, every spelling it normalises: ``rc``/``c``/``pre``,
# ``-1`` and ``rev`` post-releases, ``-``/``_``/``.`` separators, any case). Torch never uses
# an epoch, so only an explicit ``0!`` is accepted; any other epoch counts as unparseable.
_TORCH_VERSION = re.compile(
    r"""
    \s* v?
    (?:0!)?
    (?P<release>[0-9]+(?:\.[0-9]+)*)
    (?P<pre>[-_.]?(?:alpha|beta|preview|pre|rc|a|b|c)[-_.]?[0-9]*)?
    (?P<post>-[0-9]+|[-_.]?(?:post|rev|r)[-_.]?[0-9]*)?
    (?P<dev>[-_.]?dev[-_.]?[0-9]*)?
    (?:\+[a-z0-9]+(?:[-_.][a-z0-9]+)*)?
    \s*
    """,
    re.VERBOSE | re.IGNORECASE,
)


def weights_only_is_safe(version: str) -> bool:
    """Whether this torch's ``weights_only=True`` loader is a boundary (>= 2.6.0, PEP 440 order).

    The release tuples are compared first (``2.6`` == ``2.6.0``). At an equal release a
    pre-release (``2.6.0rc1``, even ``2.6.0rc1.post1``) or a dev build (``2.6.0.dev2024…``) is
    older, and a post-release (``2.6.0.post1``, also ``2.6.0.post1.dev0``) is newer. A local
    part (``+cu121``) is ignored. A version that is not PEP 440 counts as older: fail closed.
    """
    match = _TORCH_VERSION.fullmatch(version)
    if match is None:
        return False
    release: list[int] = [int(part) for part in match.group("release").split(".")]
    while len(release) > 1 and release[-1] == 0:
        release.pop()
    safe: list[int] = list(SAFE_WEIGHTS_ONLY_TORCH)
    while len(safe) > 1 and safe[-1] == 0:
        safe.pop()
    if release != safe:
        return release > safe
    if match.group("pre"):
        return False
    if match.group("post"):
        return True
    return not match.group("dev")


def _load_weights(torch: Any, path: str, *, trust_pickle: bool = False) -> dict[str, object]:
    """Load a state dict, preferring the safe unpickler; anything that can run code is opt-in.

    ``weights_only=True`` refuses globals other than tensors, which many older checkpoints
    need (numpy scalars, small helper objects). Falling back to the legacy pickle loader would
    execute code embedded in a user-supplied file, so it is only used when ``trust_pickle`` is
    set (manifest option ``trust_checkpoint_pickle=true``); the default is a clear error that
    names that option. On torch older than 2.6.0 the safe loader itself is not safe
    (CVE-2025-32434) and before 1.13 it does not exist, so there every load needs the same
    opt-in and is refused before ``torch.load`` runs.
    """
    # Defensive repeats of the archive guards: the seam must not hand a link, a directory or
    # an empty file to torch.load even if it is constructed directly.
    if os.path.islink(path):
        raise EngineError(f"weights {path!r} is a symbolic link; refusing it")
    if not os.path.isfile(path):
        raise EngineError(f"weights {path!r} is not a regular file")
    if os.path.getsize(path) == 0:
        raise EngineError(f"weights {path!r} is empty")
    version = str(getattr(torch, "__version__", "") or "")
    if not trust_pickle and not weights_only_is_safe(version):
        raise EngineError(
            f"this torch ({version or 'unknown version'}) is not a 2.6.0 or newer release; "
            "before 2.6.0, torch.load(weights_only=True) can still run code embedded in a "
            f"checkpoint (CVE-2025-32434; before 1.13 it has no weights_only at all), so {path} "
            "is not loaded; upgrade torch in the OpenCOOD environment to 2.6.0 or newer, or pass "
            "--option trust_checkpoint_pickle=true only if you trust this checkpoint"
        )
    try:
        state = torch.load(path, map_location="cpu", weights_only=True)
    except Exception as safe_error:  # noqa: BLE001 - the safe unpickler could not read it
        if not trust_pickle:
            raise EngineError(
                f"cannot load weights {path} with torch.load(weights_only=True): {safe_error}. "
                "The checkpoint probably needs the legacy pickle loader, which executes code "
                "embedded in the file; pass --option trust_checkpoint_pickle=true only if you "
                "trust this checkpoint"
            ) from None
        # torch before 1.13 rejects the keyword; its plain load is the legacy loader.
        no_argument = isinstance(safe_error, TypeError) and "weights_only" in str(safe_error)
        try:
            if no_argument:
                state = torch.load(path, map_location="cpu")
            else:
                state = torch.load(path, map_location="cpu", weights_only=False)
        except Exception as exc:  # noqa: BLE001 - a bad file is reported to the parent
            raise EngineError(f"cannot load weights {path}: {exc}") from None
    if not isinstance(state, dict):
        raise EngineError(f"weights file {path} does not hold a state dict")
    for key in ("model", "state_dict", "model_state_dict", "net"):
        inner = state.get(key)
        if isinstance(inner, dict):
            state = inner
            break
    state = {str(key): value for key, value in state.items()}
    if state and all(key.startswith("module.") for key in state):
        state = {key[len("module.") :]: value for key, value in state.items()}
    if not state:
        raise EngineError(f"weights file {path} holds no parameters")
    return state


def _to_list(value: object) -> list:
    """A tensor/ndarray/sequence as plain Python lists (the protocol's format)."""
    if value is None:
        return []
    if hasattr(value, "detach"):
        value = value.detach().cpu().numpy()  # type: ignore[union-attr]
    if hasattr(value, "tolist"):
        return list(value.tolist())  # type: ignore[union-attr]
    return list(value)  # type: ignore[arg-type]


def dataset_frame(base_data: object) -> dict[str, object]:
    """The injected frame in the types the real OpenCOOD dataset consumes.

    ``lidar_np`` becomes a float32 ``(n, 4)`` ndarray (the dtype ``pcd_utils.pcd_to_np``
    returns) and ``transformation_matrix``/``gt_transformation_matrix``/
    ``spatial_correction_matrix`` become float64 ``(4, 4)`` ndarrays (what ``x_to_world`` and
    ``np.eye`` produce upstream). ``lidar_pose`` stays a 6-float list and ``vehicles`` a dict,
    as upstream keeps them. Converting here, once per frame, means a list-shaped batch fails
    with a clear EngineError instead of a TypeError deep inside the dataset.
    """
    if not isinstance(base_data, dict):
        raise EngineError(f"the injected frame must be a dict, got {type(base_data).__name__}")
    frame: dict[str, object] = {}
    for cav_id, cav in base_data.items():
        if not isinstance(cav, dict):
            raise EngineError(f"CAV {cav_id!r}: the CAV content must be a dict")
        params = cav.get("params")
        if not isinstance(params, dict):
            raise EngineError(f"CAV {cav_id!r}: params must be a dict")
        try:
            lidar = np.asarray(cav.get("lidar_np"), dtype=np.float32)
        except (TypeError, ValueError) as exc:
            raise EngineError(f"CAV {cav_id!r}: lidar_np is not a numeric array: {exc}") from None
        if lidar.ndim != 2 or lidar.shape[1] != 4:
            raise EngineError(
                f"CAV {cav_id!r}: lidar_np must be (n, 4) [x, y, z, intensity], "
                f"got shape {lidar.shape}"
            )
        converted = dict(params)
        for key in (
            "transformation_matrix",
            "gt_transformation_matrix",
            "spatial_correction_matrix",
        ):
            try:
                matrix = np.asarray(converted.get(key), dtype=np.float64)
            except (TypeError, ValueError) as exc:
                raise EngineError(f"CAV {cav_id!r}: {key} is not a numeric matrix: {exc}") from None
            if matrix.shape != (4, 4):
                raise EngineError(
                    f"CAV {cav_id!r}: {key} must be a 4x4 matrix, got shape {matrix.shape}"
                )
            converted[key] = matrix
        pose = converted.get("lidar_pose")
        if not isinstance(pose, (list, tuple)) or len(pose) != 6:
            raise EngineError(f"CAV {cav_id!r}: lidar_pose must be [x, y, z, roll, yaw, pitch]")
        converted["lidar_pose"] = [float(value) for value in pose]
        if not isinstance(converted.get("vehicles"), dict):
            converted["vehicles"] = {}
        frame[cav_id] = {**cav, "lidar_np": lidar, "params": converted}
    return frame


class OpenCOODEngine:
    """One loaded checkpoint: build once per worker, ``infer`` once per frame."""

    def __init__(
        self,
        config_path: str,
        weights_path: str,
        *,
        work_dir: str,
        device: str = "",
        score_threshold: float = -1.0,
        allow_partial_weights: bool = False,
        trust_checkpoint_pickle: bool = False,
        config_overrides: list | None = None,
        log=None,
        package: str = "opencood",
    ) -> None:
        # ``package`` is the top-level package with OpenCOOD's layout (``opencood``, or a
        # registered codebase's, such as ``v2xvit``); the worker has already checked where
        # it was imported from when it came from a code folder (``opencood_codebase``).
        self._log = log or (lambda text: None)
        self._torch = _module("torch")
        self._numpy = _module("numpy")
        datasets = _module(f"{package}.data_utils.datasets")
        yaml_utils = _module(f"{package}.hypes_yaml.yaml_utils")
        self._train_utils = _module(f"{package}.tools.train_utils")
        if not callable(getattr(yaml_utils, "load_yaml", None)):
            raise EngineError(f"{package}.hypes_yaml.yaml_utils.load_yaml is not available")
        if not callable(getattr(self._train_utils, "create_model", None)):
            raise EngineError(f"{package}.tools.train_utils.create_model is not available")
        # Imported here, beside opencood_config: both are read only once a model is built.
        import opencood_overrides  # noqa: PLC0415

        overrides = list(config_overrides or [])
        try:
            opencood_overrides.score_threshold_conflict(overrides, score_threshold)
        except opencood_overrides.OverrideRefused as exc:
            raise EngineError(f"config overrides: {exc}") from None
        loaded, self.config_loader, self.config_overrides = _read_config(
            yaml_utils,
            config_path,
            trust=bool(trust_checkpoint_pickle),
            log=self._log,
            overrides=overrides,
        )
        for line in opencood_overrides.log_lines(self.config_overrides):
            self._log(line)
        if not isinstance(loaded, dict):
            raise EngineError(f"the checkpoint config {config_path} is not a mapping")
        # Recorded from the config as loaded, before anything below edits a copy of it.
        self.trained_with_noise = trained_with_noise(loaded)
        self.model_name = model_name(loaded)
        config = copy.deepcopy(loaded)
        self.config = config  # read by feature capture for the grid (opencood_features)
        self.fusion = _fusion_of(config)
        self.order = _order_of(config)
        _refuse_flat_boxes(config)
        train_params = config.get("train_params")
        self.max_cav = int(
            (train_params or {}).get("max_cav", 7) if isinstance(train_params, dict) else 7
        )
        com_range = getattr(datasets, "COM_RANGE", None)
        if not isinstance(com_range, (int, float)):
            raise EngineError(f"{package}.data_utils.datasets.COM_RANGE is not available")
        self.com_range = float(com_range)
        if score_threshold >= 0.0:
            postprocess = config["postprocess"]
            assert isinstance(postprocess, dict)
            target_args = postprocess.setdefault("target_args", {})
            assert isinstance(target_args, dict)
            target_args["score_threshold"] = float(score_threshold)
            self.score_threshold = float(score_threshold)
        else:
            self.score_threshold = -1.0
        dataset_class = getattr(datasets, self.fusion, None)
        if dataset_class is None:
            raise EngineError(f"{package}.data_utils.datasets has no {self.fusion}")
        # The dataset's __init__ enumerates its roots even in test mode: give it empty ones,
        # and remove them again once it has built its (empty) bookkeeping. Nothing reads them
        # afterwards because only retrieve_base_data is used.
        dataset_root = tempfile.mkdtemp(prefix="opencood-dataset-", dir=work_dir)
        for split in ("train", "validate"):
            os.makedirs(os.path.join(dataset_root, split), exist_ok=True)
        config["root_dir"] = os.path.join(dataset_root, "train")
        config["validate_dir"] = os.path.join(dataset_root, "validate")

        injected: dict[str, dict[str, object] | None] = {"frame": None}

        class _Injected(dataset_class):  # type: ignore[misc, valid-type]
            def retrieve_base_data(self, idx, cur_ego_pose_flag=True):  # noqa: ANN001, ANN201
                if injected["frame"] is None:
                    raise EngineError("no frame has been injected into the dataset")
                return injected["frame"]

        try:
            self._dataset = _Injected(config, visualize=False, train=False)
        except Exception as exc:  # noqa: BLE001 - dataset construction errors are the env's
            raise EngineError(
                f"cannot build {self.fusion} from the checkpoint config: {exc}"
            ) from None
        finally:
            shutil.rmtree(dataset_root, ignore_errors=True)
        self._injected = injected
        self.device = device or "cpu"
        if self.device.startswith("cuda") and not self._torch.cuda.is_available():
            raise EngineError(f"device {self.device} was asked for but torch sees no CUDA")
        try:
            self.model = self._train_utils.create_model(config)
        except Exception as exc:  # noqa: BLE001 - model construction errors are the env's
            raise EngineError(f"cannot build the model from the checkpoint config: {exc}") from None
        self.allow_partial_weights = bool(allow_partial_weights)
        self.trust_checkpoint_pickle = bool(trust_checkpoint_pickle)
        state = _load_weights(self._torch, weights_path, trust_pickle=self.trust_checkpoint_pickle)
        try:
            self.model.load_state_dict(state, strict=True)
            self.partial_weights = False
        except Exception as strict_error:  # noqa: BLE001 - the strict loader names the keys
            if not self.allow_partial_weights:
                raise EngineError(
                    "the checkpoint's tensors do not match the model exactly "
                    f"({strict_error}); pass --option allow_partial_weights=true to load it "
                    "non-strictly and log the skipped tensors"
                ) from None
            try:
                result = self.model.load_state_dict(state, strict=False)
            except Exception as exc:  # noqa: BLE001 - shape mismatches are still fatal
                raise EngineError(f"the weights do not fit the model: {exc}") from None
            missing = list(getattr(result, "missing_keys", []) or [])
            unexpected = list(getattr(result, "unexpected_keys", []) or [])
            if len(unexpected) == len(state):
                raise EngineError(
                    "none of the checkpoint's parameter names matches the model; the config "
                    "and the weights are probably from different experiments"
                ) from None
            self.partial_weights = True
            self._log(
                "loaded non-strictly (allow_partial_weights=true): "
                f"{len(state) - len(unexpected)} of {len(state)} checkpoint tensors used, "
                f"{len(missing)} model tensors without weights, {len(unexpected)} skipped"
            )
        try:
            self.model.to(self.device)
        except Exception as exc:  # noqa: BLE001 - a CPU-only build asked for cuda, etc.
            raise EngineError(f"cannot move the model to {self.device}: {exc}") from None
        self.model.eval()
        # A first seed for anything the build itself draws; `infer` reseeds per frame.
        self._numpy.random.seed(0)
        self._torch.manual_seed(0)
        self._log(
            f"OpenCOOD {self.fusion}: max_cav {self.max_cav}, com_range {self.com_range:g} m, "
            f"box order {self.order}, device {self.device}"
        )

    # -- inference -----------------------------------------------------------------------

    def infer(
        self, base_data: dict[str, object], *, scene_id: str = "", time_us: int = 0
    ) -> list[dict[str, object]]:
        """One frame's predictions as ``[{center, size_lwh, heading, score}]`` in the ego frame.

        The point shuffle is seeded from ``(scene_id, time_us)`` (``frame_seed``) so a second
        pass over the same frame in the same worker repeats it.
        """
        seed = frame_seed(scene_id, time_us)
        self._numpy.random.seed(seed)
        self._torch.manual_seed(seed)
        self._injected["frame"] = dataset_frame(base_data)
        try:
            item = self._dataset[0]
            batch = self._dataset.collate_batch_test([item])
            # OpenCOOD's collate_batch_test returns a dict of tensors keyed by agent role.
            # typing.Dict, not dict[...]: cast evaluates its first argument at run time, and
            # the user's OpenCOOD environment may be Python 3.7 (dict[...] needs 3.9).
            batch = cast(Dict[str, object], self._to_device(batch))
            with self._torch.no_grad():
                output = self.model(batch["ego"])
            processed = self._dataset.post_process(batch, {"ego": output})
        except EngineError:
            raise
        except Exception as exc:  # noqa: BLE001 - report the user's stack, not a bare traceback
            raise EngineError(f"OpenCOOD inference failed: {type(exc).__name__}: {exc}") from None
        pred = _to_list(processed[0])
        scores = _to_list(processed[1])
        try:
            return boxes_from_opencood(pred, self.order, scores)
        except ConvertError as exc:
            raise EngineError(f"OpenCOOD returned boxes this plugin cannot read: {exc}") from None

    def _to_device(self, value: object) -> object:
        to_device = getattr(self._train_utils, "to_device", None)
        if callable(to_device):
            try:
                return to_device(value, self.device)
            except Exception:  # noqa: BLE001 - fall back to a plain recursive move
                pass
        if isinstance(value, dict):
            return {key: self._to_device(item) for key, item in value.items()}
        if isinstance(value, list):
            return [self._to_device(item) for item in value]
        if hasattr(value, "to"):
            return value.to(self.device)  # type: ignore[union-attr]
        return value

    def describe(self) -> dict[str, str]:
        """The loaded configuration, for the worker's ``plugin.log`` (not for the protocol).

        ``model`` and ``fusion`` are what the checkpoint's own config names; a model key is
        only a label, so these two say what a run really loaded.
        """
        return {
            "model": self.model_name,
            "fusion": self.fusion,
            "max_cav": str(self.max_cav),
            "com_range_m": f"{self.com_range:g}",
            "box_order": self.order,
            "score_threshold": (
                "checkpoint config" if self.score_threshold < 0.0 else f"{self.score_threshold:g}"
            ),
            "device": self.device,
            "weights": "partial allowed" if self.partial_weights else "strict",
            "pickle_fallback": "allowed" if self.trust_checkpoint_pickle else "refused",
            "config_loader": self.config_loader,
            "config_overrides": str(len(self.config_overrides)),
            "trained_with_noise": (
                "unknown (no wild_setting)"
                if self.trained_with_noise is None
                else json.dumps(self.trained_with_noise, sort_keys=True)
            ),
            "eval_noise": "none",
        }
