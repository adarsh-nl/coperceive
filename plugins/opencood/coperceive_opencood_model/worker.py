# SPDX-License-Identifier: Apache-2.0
"""The OpenCOOD plugin's protocol-1 worker (standard library + numpy/torch via the checkpoint).

Started by coperceive as ``python worker.py --model <name> --checkpoint FILE --code-dir DIR``
from the plugin directory, in the user's OpenCOOD conda environment. ``hello`` reports the MD5
of the checkpoint archive (hashed here and again by the parent), the OpenCOOD/torch versions
and ``code_commit``: the commit of the code folder, after the clone check (null without a
code folder; absent when the folder fails the check, which every configure then reports). The
first ``configure`` extracts the archive into the work directory, reads the checkpoint's own
``config.yaml`` and loads the model through the seam in ``engine``; every later ``frame`` is
built from the protocol's poses and lidar sweeps (``batch``), run through OpenCOOD's own
inference pipeline, and converted back to schema 1 world boxes (``convert``). When the
parent applies a fault spec, ``faults`` checks that both sides mean the same ego, passes
each CAV's applied delay on and makes the run report the faults as its evaluation noise.

The models this worker serves are the keys of the manifest beside it: it has no list of its
own, so registering a model is a manifest entry and nothing else. That manifest is the file
named ``model.yaml`` in the worker's folder and no other: the command line has no manifest
argument, so a manifest under another file name (``--manifest other.yaml``) is checked by the
parent but not read here, and a key only that file lists is refused before ``hello``. A model
key is only a label here; the architecture always comes from the checkpoint's own config, and
the ``loaded:`` line of ``plugin.log`` names the model and fusion class that config states.

Standard output carries protocol lines and nothing else: ``main`` keeps it for them and sends
whatever OpenCOOD or a library prints to standard error (``_reserve_stdout``).

The worker imports neither coperceive nor any vendored OpenCOOD code: OpenCOOD is imported
from the conda environment at runtime, behind ``engine``. With ``--option code_dir`` (and
``code_package``) the package comes instead from a clone that ``coperceive model clone``
made, after ``codebase`` has checked that clone again, and only from there. Ground truth is
never read; the scene directory is never touched. ``--option checkpoint=FILE`` is required
and the checkpoint archive's contents are unverified until Adarsh runs the read-only cluster
checks in ``docs/models/opencood.md``.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import time
import traceback
from typing import Any, cast

import opencood_batch as batch
import opencood_checkpoint as checkpoint
import opencood_codebase as codebase
import opencood_convert as convert
import opencood_engine as engine
import opencood_faults as faults
import opencood_features as features
import opencood_overrides as overrides
import opencood_transmit as transmit

PROTOCOL = 1
PLUGIN = "opencood"
VERSION = "0.1.0"
# The manifest this worker ships beside; ``{plugin_dir}`` is the manifest file's parent.
PLUGIN_DIR = os.path.dirname(os.path.abspath(__file__))
MANIFEST_PATH = os.path.join(PLUGIN_DIR, "model.yaml")
DEFAULT_CATEGORY = "vehicle"  # the V2XSet/OPV2V releases annotate vehicles only


def _mapping(value: object) -> dict[str, Any] | None:
    """``value`` as a JSON object (str keys), or ``None``; typed for the checks below."""
    return cast("dict[str, Any]", value) if isinstance(value, dict) else None


# Where protocol lines go once ``main`` serves (``_reserve_stdout``); None: standard output.
_protocol_stream: Any = None


def _reserve_stdout() -> None:
    """Keep the parent's channel for protocol lines; all other output goes to stderr.

    The parent ends a run at the first line on this process's standard output that is not a
    message, and a model may print (OpenCOOD's Where2comm fusion does while it is built). So
    the messages get a private copy of descriptor 1, and standard output becomes standard
    error, which the parent writes to ``plugin.log``: ``sys.stdout`` for Python code, the
    descriptor for native code and child processes. Nothing is put back afterwards, because
    native code may write its buffered text as late as at the end of the process.
    """
    global _protocol_stream
    sys.stdout.flush()
    # Like standard output itself, the private descriptor stays open until the process ends.
    _protocol_stream = open(os.dup(1), "w", encoding="utf-8", newline="\n", closefd=False)
    os.dup2(2, 1)
    sys.stdout = sys.stderr


def _emit(payload: dict[str, Any]) -> None:
    payload.setdefault("protocol", PROTOCOL)
    stream = sys.stdout if _protocol_stream is None else _protocol_stream
    stream.write(json.dumps(payload, allow_nan=False) + "\n")
    stream.flush()


def _log(text: str) -> None:
    sys.stderr.write(str(text) + "\n")
    sys.stderr.flush()


def _error(frame_id: int | None, code: str, message: str) -> None:
    _emit({"type": "error", "id": frame_id, "code": code, "message": str(message)[:2000]})


def _progress(text: str, fraction: float | None = None) -> None:
    _emit({"type": "progress", "id": None, "fraction": fraction, "text": text})


def _md5_of(path: str) -> str:
    return checkpoint.md5_of(path)


def manifest_models(path: str) -> list[str]:
    """The model keys of the manifest at ``path``, in file order.

    Raises ``ImportError`` without PyYAML, ``OSError`` when the file cannot be read and
    ``ValueError`` when it is not a manifest with a ``models`` mapping.
    """
    import yaml  # noqa: PLC0415 - PyYAML comes from the OpenCOOD environment, lazily

    with open(path, "rb") as handle:  # PyYAML detects UTF-8/UTF-16 itself
        try:
            payload = yaml.safe_load(handle)
        except yaml.YAMLError as exc:
            raise ValueError(f"{path} is not valid YAML: {exc}") from None
    manifest = _mapping(payload)
    models = _mapping(manifest.get("models")) if manifest is not None else None
    if not models:
        raise ValueError(f"{path} has no models mapping")
    return [str(key) for key in models]


def served_models(requested: str, path: str = MANIFEST_PATH) -> list[str]:
    """What ``hello.models`` lists: every model of the manifest beside the worker.

    When that manifest cannot be read here (PyYAML is missing from this environment, or the
    file is not beside the worker), the worker still says ``hello`` with the one model it
    was started for and gives the reason on stderr: the parent has already checked that key
    against the manifest it loaded, and ``hello`` keeps reporting the environment.
    """
    try:
        return manifest_models(path)
    except (ImportError, OSError, ValueError) as exc:
        _log(
            f"the model list could not be read from {path} ({type(exc).__name__}: {exc}); "
            f"serving only {requested!r}. Install PyYAML in this environment and keep "
            "model.yaml beside worker.py to list every model."
        )
        return [requested]


def _option(message: dict[str, Any], key: str, default: object = "") -> object:
    options = _mapping(message.get("options"))
    if options is None:
        return default
    value: object = options.get(key, default)
    return default if value is None else value


def _bool_option(message: dict[str, Any], key: str, default: bool = False) -> bool:
    """A boolean option value from configure; anything that is not a bool falls back."""
    value = _option(message, key, default)
    return value if isinstance(value, bool) else default


def _positive_int_option(message: dict[str, Any], key: str, default: int) -> int:
    """A positive integer option value from configure; anything else falls back."""
    value = _option(message, key, default)
    if isinstance(value, bool):
        return default
    number: Any = value  # int() decides; anything it refuses falls back below
    try:
        parsed = int(number)
    except (TypeError, ValueError):
        return default
    return parsed if parsed > 0 else default


def _score_threshold(message: dict[str, Any]) -> float:
    """``score_threshold`` from configure: a negative value (or absent) means the config's own.

    ``0`` is a real override (drop boxes below score 0, like the checkpoint config can), so
    it must not be treated as falsy and replaced by -1.
    """
    value = _option(message, "score_threshold", -1.0)
    if isinstance(value, bool):
        return -1.0
    number: Any = value  # float() decides; anything it refuses falls back below
    try:
        return float(number)
    except (TypeError, ValueError):
        return -1.0


def _as_str_list(value: object) -> list[dict[str, str]]:
    """The ``agents`` list of a configure message as ``{agent_id, agent_type}`` dicts."""
    if not isinstance(value, list):
        return []
    out: list[dict[str, str]] = []
    for entry in cast("list[object]", value):
        item = _mapping(entry)
        if item is not None:
            agent_id = item.get("agent_id")
            agent_type = item.get("agent_type")
            if isinstance(agent_id, str) and agent_id:
                out.append({"agent_id": agent_id, "agent_type": str(agent_type or "other")})
    return out


def _choose_ego(agents: list[dict[str, str]], pinned: str) -> str:
    """The ego agent id for this scene: ``pinned`` when set, else the first vehicle.

    The empty default mirrors OpenCOOD's own dataset rule: its CAV list is sorted and the
    first non-negative CAV id is the ego (V2XSet's roadside unit ``-1`` sorts last and is not
    an ego), so the first vehicle in ``configure.agents`` is the closest analogue. A pinned
    ego must be one of the scene's listed agents; whether it has a pose and sweep is a
    per-frame question — a frame without the ego's data yields no boxes, as before.
    """
    agent_ids = [agent["agent_id"] for agent in agents]
    if pinned:
        if pinned not in agent_ids:
            raise ValueError(
                f"ego_agent {pinned!r} is not a listed agent of this scene; listed agents: "
                + (", ".join(agent_ids) or "none")
            )
        return pinned
    ego = batch.ego_agent_id(agents)
    if ego is None:
        raise ValueError(
            "this plugin needs a vehicle ego: the scene has no vehicle agent (fused output "
            "is attributed to the ego vehicle); pass --option ego_agent=<agent id> to choose one"
        )
    return ego


class Worker:
    def __init__(
        self,
        model: str,
        checkpoint_path: str,
        models: list[str] | None = None,
        code_dir: str | None = None,
    ) -> None:
        self.model = model
        self.models = list(models) if models else [model]
        self.checkpoint_path = os.path.abspath(checkpoint_path) if checkpoint_path else ""
        # The code folder the worker was started for (None: its command named none, as an
        # older manifest's does; then hello reports no code_commit at all).
        self.code_dir = code_dir
        self.agents: list[dict[str, str]] = []
        self.sensors: object = []
        self.ego: str | None = None
        # configure.faults of the current scene: set only when the parent applied a fault spec.
        self.faults: dict[str, Any] | None = None
        self.engine: engine.OpenCOODEngine | None = None
        self.scene_id: str | None = None
        self.source = "fused"
        self._pending_conversion_s = 0.0
        self._pending_inference_s = 0.0
        self._config_rel = ""
        self._weights_rel = ""
        # Feature capture: off, with no hook on the model, unless configure asks for it.
        self.capture = features.CaptureSession(_log)
        # Transmitted-feature sizes and bit width: likewise off without --option transmit_bits.
        self.transmit = transmit.TransmitSession(_log)

    # -- hello ---------------------------------------------------------------------------

    def hello(self) -> None:
        environment = {
            "python": sys.version.split()[0],
            "checkpoint_md5": self._own_digest(),
        }
        environment.update(engine.torch_environment())
        environment.update(engine.opencood_environment())
        if self.checkpoint_path:
            try:
                environment["checkpoint_md5"] = _md5_of(self.checkpoint_path)
                environment["checkpoint_path"] = self.checkpoint_path
            except OSError as exc:
                environment["checkpoint_error"] = str(exc)[:300]
        hello: dict[str, Any] = {
            "type": "hello",
            "plugin": PLUGIN,
            "version": VERSION,
            "models": list(self.models),
            "capabilities": {"live": False, "cancel": False, "max_inflight": 1},
            "environment": environment,
            "git_commit": None,
        }
        hello.update(self._code_commit())
        _emit(hello)

    def _code_commit(self) -> dict[str, Any]:
        """``code_commit`` for hello: the code folder's commit once it passed the clone
        check (nothing is imported here), null without a code folder; no key at all when the
        worker was started without --code-dir or the folder fails the check."""
        if self.code_dir is None:
            return {}
        if not self.code_dir:
            return {"code_commit": None}
        try:
            commit = codebase.checked_commit(codebase.from_options(self.code_dir, ""))
        except codebase.CodebaseError as exc:
            _log(f"code: the code folder was not taken at start: {exc}")
            return {}
        return {"code_commit": commit}

    def _own_digest(self) -> str:
        return _md5_of(os.path.abspath(__file__))

    # -- loop ----------------------------------------------------------------------------

    def run(self) -> int:
        try:
            return self._serve()
        finally:
            self.capture.close()  # the run ended: no hook stays on the model
            self.transmit.close()

    def _serve(self) -> int:
        self.hello()
        for line in sys.stdin:
            try:
                message = json.loads(line)
            except ValueError:
                _error(None, "bad_message", "not JSON")
                continue
            parsed = _mapping(message)
            if parsed is None:
                _error(None, "bad_message", "a protocol line is a JSON object")
                continue
            message = parsed
            kind: object = message.get("type")
            if kind == "configure":
                self._configure(message)
            elif kind == "frame":
                self._frame(message)
            elif kind == "cancel":
                continue  # frames are answered synchronously, so nothing is outstanding
            elif kind == "bye":
                return 0
            else:
                _error(None, "bad_message", f"unknown type {kind!r}")
        return 0

    # -- configure -----------------------------------------------------------------------

    def _configure(self, message: dict[str, Any]) -> None:
        if message.get("model") != self.model:
            _error(None, "unsupported", f"this worker serves {self.model}")
            return
        self.agents = _as_str_list(message.get("agents"))
        if not self.agents:
            _error(None, "unsupported", "this scene has no agents to fuse")
            return
        self.ego = None  # a scene refused for its ego or its faults answers no frame
        try:
            ego = _choose_ego(self.agents, str(_option(message, "ego_agent", "") or ""))
            # A fault spec is applied around one ego: the parent's must be this one.
            self.faults = faults.run_faults(message)
            faults.check_ego(self.faults, ego)
        except ValueError as exc:
            _error(None, "unsupported", str(exc))
            return
        self.ego = ego
        sensors: object = message.get("sensors")
        listed = cast("list[object]", sensors) if isinstance(sensors, list) else []
        if not any((_mapping(sensor) or {}).get("modality") == "lidar" for sensor in listed):
            _error(None, "unsupported", "this scene has no lidar sensor")
            return
        self.sensors = sensors
        option_path = str(_option(message, "checkpoint", "") or "")
        if not option_path:
            _error(
                None,
                "unsupported",
                "--option checkpoint=FILE is required: the path of the OpenCOOD checkpoint "
                "archive (.zip). Model check and the first cluster run need it too.",
            )
            return
        if self.checkpoint_path and os.path.abspath(option_path) != self.checkpoint_path:
            _error(
                None,
                "configure_failed",
                f"the worker was started with checkpoint {self.checkpoint_path!r} but "
                f"configure names {os.path.abspath(option_path)!r}; one worker runs one checkpoint",
            )
            return
        self.scene_id = str(message.get("scene_id") or "")
        self.source = str(message.get("source") or "fused")
        try:
            if self.engine is None:
                self._load_engine(message, option_path)
        except (
            checkpoint.CheckpointError,
            codebase.CodebaseError,
            engine.EngineError,
            convert.ConvertError,
            OSError,
        ) as exc:
            _error(None, "configure_failed", f"{type(exc).__name__}: {exc}")
            return
        try:
            # Before feature capture registers its hooks: hooks run in the order they were
            # registered, so a captured map shows what the fusion received.
            self.transmit.configure(_option(message, transmit.OPTION, transmit.OFF), self.engine)
        except transmit.TransmitUnavailable as exc:
            self.ego = None
            _error(None, "unsupported", str(exc))
            return
        # The model the checkpoint's config names, the one plugin.log's "loaded:" line
        # shows: a run records what it loaded, not only the key it was started under.
        loaded_model = getattr(self.engine, "model_name", None)
        if loaded_model == engine.MODEL_NAME_UNKNOWN:
            loaded_model = None  # the config names no model: not known, not another model
        configured: dict[str, Any] = {
            "type": "configured",
            "scene_id": message.get("scene_id"),
            # Without a fault spec, frames go out with time_delay 0 and an identity spatial
            # correction: "none". With one, the frames carry the parent's faults and the run
            # says so. What the checkpoint was trained with is only recorded, never applied.
            "eval_noise": faults.eval_noise(self.faults),
            "trained_with_noise": getattr(self.engine, "trained_with_noise", None),
            # null when the engine does not name it (the child does not know).
            "loaded_model": loaded_model if isinstance(loaded_model, str) else None,
        }
        timings: dict[str, float] = {}
        if self._pending_conversion_s > 0.0:
            timings["conversion_s"] = round(self._pending_conversion_s, 3)
            self._pending_conversion_s = 0.0
        if self._pending_inference_s > 0.0:
            timings["inference_s"] = round(self._pending_inference_s, 3)
            self._pending_inference_s = 0.0
        if timings:
            configured["timings"] = timings
        capture = self.capture.configure(message, self.engine, self.model)
        if capture is not None:
            configured["capture"] = capture
        _emit(configured)

    def _load_engine(self, message: dict[str, Any], option_path: str) -> None:
        work_dir = str(message.get("work_dir") or os.environ.get("COPERCEIVE_MODEL_WORK") or "")
        if not work_dir:
            # No "." fallback: the extraction and the engine's scratch roots go here, and a
            # child started with cwd=work_dir would otherwise write into an arbitrary place.
            raise engine.EngineError(
                "configure has no work_dir and COPERCEIVE_MODEL_WORK is unset; the parent "
                "must give the worker a work directory"
            )
        config_hint = str(_option(message, "checkpoint_config", "") or "")
        weights_hint = str(_option(message, "checkpoint_weights", "") or "")
        max_bytes = _positive_int_option(
            message, "max_checkpoint_bytes", checkpoint.DEFAULT_MAX_CHECKPOINT_BYTES
        )
        # Checked as text first, so a mistyped option fails before the extraction.
        code = codebase.from_options(
            str(_option(message, "code_dir", "") or ""),
            str(_option(message, "code_package", "") or ""),
            _bool_option(message, "code_build"),
        )
        if self.code_dir is not None and code.folder != self.code_dir:
            # hello reported the commit of the folder the worker was started for.
            raise codebase.CodebaseError(
                f"the worker was started for the code folder {self.code_dir or '(none)'} but "
                f"configure names {code.folder or '(none)'}; one worker runs one code folder"
            )
        _progress("extracting the checkpoint archive", 0.1)
        # Extract under the work directory (the Slurm job's scratch), and remove the
        # extraction as soon as the config is parsed and the weights are in memory: a
        # multi-GB checkpoint must not stay under <out>/.work on a local run.
        destination = tempfile.mkdtemp(prefix="opencood-checkpoint-", dir=work_dir)
        started = time.monotonic()
        try:
            config_path, weights_path, written = checkpoint.prepare(
                option_path,
                destination,
                config_hint=config_hint,
                weights_hint=weights_hint,
                max_bytes=max_bytes,
            )
            self._config_rel = os.path.relpath(config_path, destination)
            self._weights_rel = os.path.relpath(weights_path, destination)
            _log(
                f"checkpoint {option_path}: {len(written)} files extracted; config "
                f"{self._config_rel}, weights {self._weights_rel}"
            )
            device = str(_option(message, "device", "") or "") or str(message.get("device") or "")
            score_threshold = _score_threshold(message)
            try:
                config_overrides = overrides.parse_option(
                    str(_option(message, overrides.OPTION, "") or "")
                )
            except overrides.OverrideRefused as exc:
                raise engine.EngineError(str(exc)) from None
            if code.folder:
                # Just before the first import from the folder: the clone check again, then
                # the package from that folder only.
                _progress("checking the code folder", 0.4)
                codebase.prepare(code, PLUGIN_DIR)
            _progress("loading the OpenCOOD model from the checkpoint config", 0.5)
            loaded = engine.OpenCOODEngine(
                config_path,
                weights_path,
                work_dir=work_dir,
                device=device,
                score_threshold=score_threshold,
                allow_partial_weights=_bool_option(message, "allow_partial_weights"),
                trust_checkpoint_pickle=_bool_option(message, "trust_checkpoint_pickle"),
                config_overrides=config_overrides,
                log=_log,
                package=code.package,
            )
            if code.folder or code.package != codebase.DEFAULT_PACKAGE:
                # Every module of the package the model loaded, before any frame is answered.
                modules = codebase.check_modules(code)
                location = codebase.package_location(code.package)
                built = codebase.built_modules(code)
                _log(codebase.describe(code, location, modules, built))
            self.engine = loaded
        finally:
            shutil.rmtree(destination, ignore_errors=True)
        self._pending_conversion_s = time.monotonic() - started
        description = self.engine.describe()
        if "eval_noise" in description:  # the run's, which a fault spec changes
            description["eval_noise"] = faults.eval_noise(self.faults)
        _log("loaded: " + ", ".join(f"{key}={value}" for key, value in description.items()))

    # -- frames --------------------------------------------------------------------------

    def _frame(self, message: dict[str, Any]) -> None:
        frame_id = message.get("id")
        try:
            boxes = self._answer(message)
        except (
            engine.EngineError,
            convert.ConvertError,
            checkpoint.CheckpointError,
            OSError,
            ValueError,
            KeyError,
        ) as exc:
            _error(frame_id, "frame_failed", f"{type(exc).__name__}: {exc}")
            return
        result: dict[str, Any] = {"type": "result", "id": frame_id, "boxes": boxes}
        result.update(self.capture.result_fields())  # nothing unless capture is on
        result.update(self.transmit.result_fields())  # nothing unless transmit_bits is set
        _emit(result)

    def _answer(self, message: dict[str, Any]) -> list[dict[str, Any]]:
        if self.engine is None or self.ego is None:
            raise engine.EngineError("frame before a successful configure")
        self.capture.begin()
        self.transmit.begin()
        poses = _mapping(message.get("poses")) or {}
        points_by_agent: dict[str, tuple[str, str, int, str]] = {}
        points: object = message.get("points")
        for entry in cast("list[object]", points) if isinstance(points, list) else []:
            item = _mapping(entry)
            if item is None:
                continue
            agent_id = item.get("agent_id")
            path = item.get("path")
            sensor_id = item.get("sensor_id")
            count = item.get("count")
            layout = item.get("layout")
            if not isinstance(agent_id, str) or not isinstance(path, str):
                continue
            if agent_id in points_by_agent:  # more than one lidar: the first is used
                continue
            points_by_agent[agent_id] = (
                path,
                str(sensor_id or "lidar"),
                int(count) if isinstance(count, int) else 0,
                str(layout or ""),
            )
        # The sweeps are read once per agent sent, in the order sent: that order names the
        # planes of a captured frame (each agent has its own sweep file).
        members: list[str] = []
        owners = {entry[0]: agent_id for agent_id, entry in points_by_agent.items()}

        def reader(path: str, count: int, layout: str) -> list[list[float]]:
            members.append(owners[path])
            return batch.read_points(path, count, layout)

        base_data = batch.build_base_data(
            agents=self.agents,
            sensors=self.sensors,
            poses=poses,
            points_by_agent=points_by_agent,
            com_range=self.engine.com_range,
            max_cav=self.engine.max_cav,
            preferred_ego=self.ego,
            point_reader=reader,
            # Each agent's applied delay in OpenCOOD's unit; empty without a fault spec.
            time_delays=faults.frame_time_delays(message, self.ego),
        )
        if base_data is None:
            return []
        time_us = message.get("time_us")
        started = time.monotonic()
        frame_time = int(time_us) if isinstance(time_us, int) else 0
        scene_id = self.scene_id or ""
        predictions = self.engine.infer(base_data, scene_id=scene_id, time_us=frame_time)
        self._pending_inference_s += time.monotonic() - started
        ego_pose = poses.get(self.ego)
        if ego_pose is None:
            raise engine.EngineError(f"frame has no pose for the ego agent {self.ego!r}")
        source = self.source
        boxes: list[dict[str, Any]] = []
        for prediction in predictions:
            score = prediction.get("score")
            if not isinstance(score, (int, float)):
                continue
            boxes.append(
                convert.box_to_protocol(
                    center=list(prediction["center"]),  # type: ignore[arg-type]
                    size_lwh=list(prediction["size_lwh"]),  # type: ignore[arg-type]
                    heading_deg=float(prediction["heading"]),  # type: ignore[arg-type]
                    ego_pose=ego_pose,
                    agent_id=self.ego,
                    source=source,
                    category=DEFAULT_CATEGORY,
                    score=float(score),
                )
            )
        # Last, so a frame that fails above leaves no feature files behind. Two agents that
        # share one sweep file cannot be told apart above: capture then gets no agent order.
        shared = len(owners) != len(points_by_agent)
        self.transmit.finish_frame([] if shared else members)
        self.capture.finish_frame(frame_time, [] if shared else members, self.ego, ego_pose)
        return boxes


def check_overrides(text: str) -> tuple[int, dict[str, Any]]:
    """The manifest's ``commands.config_overrides``: the overrides in the request checked
    against the checkpoint's own config, read from the archive without extracting it and
    without building a model. ``(0, diff)`` or ``(1, {"error": ...})``."""
    try:
        document: Any = json.loads(text)
        request = cast("dict[str, Any]", document) if isinstance(document, dict) else {}
        if not isinstance(request.get("options"), dict):
            raise ValueError("the request is not an object with options")
        options = cast("dict[str, Any]", request["options"])
        rows = overrides.parse_rows(request.get("overrides"))
        message = {"options": options}
        overrides.score_threshold_conflict(rows, _score_threshold(message))
        archive = str(options.get("checkpoint") or "")
        if not archive:
            raise ValueError("--option checkpoint=FILE is required: the checkpoint archive")
        hint = str(options.get("checkpoint_config") or "")
        member, data = checkpoint.read_config_member(archive, config_hint=hint)
        import opencood_config  # noqa: PLC0415 - needs PyYAML, like the engine

        try:
            config = opencood_config.parse_config(io.BytesIO(data))
            if isinstance(config, dict) and "yaml_parser" in config:
                # The rule the job applies before it calls the parser; not called here.
                package = codebase.from_options("", str(options.get("code_package") or ""))
                opencood_config.parser_name(
                    cast("dict[Any, Any]", config), f"{package.package}.hypes_yaml.yaml_utils"
                )
        except opencood_config.ConfigRefused as refused:
            raise ValueError(
                f"the checkpoint config {member} {refused}. Config overrides need this "
                "plugin's safe reader, so they are refused for this checkpoint, even with "
                "trust_checkpoint_pickle=true; run it without config overrides"
            ) from None
        checked = overrides.check(config, rows)
    except ValueError as exc:  # a refusal: CheckpointError, ConfigError, OverrideRefused
        return 1, {"error": str(exc)}
    except Exception as exc:  # noqa: BLE001 - an unreadable file is answered as one message
        return 1, {"error": f"{type(exc).__name__}: {exc}"}
    return 0, {
        "config": f"{os.path.basename(archive)}: {member}",
        "base_sha256": hashlib.sha256(data).hexdigest(),
        "overrides": checked,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True, help="a model key of the manifest (model.yaml)")
    parser.add_argument(
        "--checkpoint",
        default="",
        help="the checkpoint archive the manifest's checkpoint.option names",
    )
    parser.add_argument(
        "--code-dir",
        default=None,
        help="the code_dir option: the clone folder whose commit hello reports (empty: none)",
    )
    parser.add_argument(
        "--config-overrides",
        action="store_true",
        help=(
            "check the config overrides of a JSON request on standard input against the "
            "checkpoint's own config and print the diff as JSON (commands.config_overrides)"
        ),
    )
    args = parser.parse_args(argv)
    if args.config_overrides:
        code, answer = check_overrides(sys.stdin.read())
        print(json.dumps(answer, sort_keys=True))
        return code
    model = str(args.model)
    models = served_models(model)
    if model not in models:
        parser.error(
            f"argument --model: {model!r} is not a model of {MANIFEST_PATH}; its models are: "
            + ", ".join(models)
            + ". The worker reads only the file named model.yaml in its own folder: add the "
            "model there (a manifest under another file name, passed with --manifest, is not "
            "read by the worker)."
        )
    try:
        code_dir = None if args.code_dir is None else str(args.code_dir)
        _reserve_stdout()  # before hello, which imports torch
        return Worker(model, str(args.checkpoint), models, code_dir).run()
    except BrokenPipeError:
        return 0
    except Exception:  # noqa: BLE001 - a worker that dies still says why on stderr
        _log(traceback.format_exc())
        return 1


if __name__ == "__main__":
    sys.exit(main())
