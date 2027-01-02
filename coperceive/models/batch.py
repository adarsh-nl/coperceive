# SPDX-License-Identifier: Apache-2.0
"""Batch mode: drive a plugin over scenes and write a predictions format 1 run (ADR 0011
decision 3, spec §CLI, §Provenance, §Partial runs).

One child per run, started at the first scene that the cache cannot answer, so a run served
entirely from the cache starts none. Scenes go in name order; frames in pose-time order;
every ``result`` row passes ``to_prediction_box`` and ``validate_boxes`` before anything is
written; a scene is written with ``write_run`` when complete. A protocol violation, a child
exit, the run timeout or a stop ends the run as ``partial``; a per-scene error (a frame the
child could not serve, a frame timeout) fails that scene and the run goes on, also ``partial``.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import time
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol, cast

from coperceive.adapters.ingest import coperceive_version
from coperceive.code_state import CodeState, joined_code, recorded_code, running_code
from coperceive.errors import CoperceiveError
from coperceive.evaluation.predictions import (
    BOXES_FILE,
    PredictionBox,
    PredictionError,
    RunMeta,
    check_run_id,
    read_recorded_scene,
    read_run_meta,
    validate_boxes,
    write_run,
)
from coperceive.model import Scene
from coperceive.models.cache import CacheError, CheckpointInfo, SceneCache, checkpoint_info
from coperceive.models.capture import (
    DEFAULT_MAX_BYTES,
    FEATURES_DIR,
    FeatureStore,
    describe,
    discard_scene,
    is_feature_name,
)
from coperceive.models.faults import FaultRefused, check_fault_target, fault_ego
from coperceive.models.inputs import (
    InputFile,
    build_frame,
    remove_inputs,
    selected_sensors,
    sensor_json,
)
from coperceive.models.protocol import (
    AgentRef,
    Configure,
    Configured,
    Error,
    Message,
    Progress,
    Result,
    RunFaults,
    to_prediction_box,
)
from coperceive.models.rerun import OTHER_SETTINGS, as_record, changed_settings, recorded_fault
from coperceive.models.runner import (
    PluginProcess,
    RunnerError,
    RunnerStopped,
    RunnerTimeout,
    check_plugin_python,
)
from coperceive.models.spec import (
    Manifest,
    ModelSpec,
    ModelSpecError,
    check_options,
    manifest_sha256,
    select_model,
)
from coperceive.models.transmitted import TransmittedError, TransmittedStore, scene_sizes
from coperceive.robustness.apply import check_agents, export_perturbed_inputs
from coperceive.robustness.repair import (
    REPAIR_FILE,
    ActiveRepair,
    RepairError,
    RepairSelection,
    activate,
    repair_document,
)
from coperceive.robustness.spec import PerturbationSpec
from coperceive.scene_fingerprint import Fingerprint, fingerprint_once
from coperceive.store import read_scene
from coperceive.viewdata import pose_times, scene_directories

EXIT_OK = 0
EXIT_USER = 1
EXIT_PROTOCOL = 3
EXIT_TIMEOUT = 4
# ``--evaluate``: every selected scene complete, but scoring the run failed. A model
# failure (1, 3, 4) is never replaced by it (docs/spec/model-plugin.md, §Exit codes).
EXIT_EVAL = 5
# The run's own copy of its fault spec.
FAULT_FILE = "perturbation.json"

TimedResult = tuple[int, Result]  # (time_us, the child's result for that frame)


class BatchError(CoperceiveError):
    """A user error of ``model run`` (exit 1)."""


@dataclass(frozen=True)
class RunOptions:
    model: str | None = None
    agent_ids: tuple[str, ...] | None = None
    source: str | None = None
    scene_ids: tuple[str, ...] | None = None
    raw_root: Path | None = None
    media_roots: tuple[Path, ...] = ()
    artifacts_dir: Path | None = None
    auto_dependencies: bool = True
    options: Mapping[str, str] = field(default_factory=lambda: {})
    frame_timeout_s: float | None = None
    run_timeout_s: float | None = None
    cache: bool = True
    hash_inputs: bool = False
    work_dir: Path | None = None
    force: bool = False
    staging_seconds: float | None = None  # the rsync wall time, measured by the Slurm job
    perturbation: PerturbationSpec | None = None
    # ``--repair``: a method that corrects the faulted poses before the model sees them.
    repair: RepairSelection | None = None
    # The evaluation protocol to record for this run, so a later eval run uses it
    # by default (docs/guides/evaluate.md). None means "do not record one".
    eval_protocol: str | None = None
    # ``--evaluate``: score the run after it (``eval run``'s scoring), and the
    # ``--eval-config`` file or the ``--eval-preset`` id for it. run_batch ignores all
    # three; the command and the Slurm job act on them.
    evaluate: bool = False
    eval_config: Path | None = None
    eval_preset: str | None = None
    # ``--plugin-python``: the plugin's interpreter, replacing the manifest's environment.
    plugin_python: Path | None = None
    # ``--capture-features``: ask the plugin for feature maps and store them beside the
    # boxes, at most ``capture_max_bytes`` per run (docs/spec/feature-capture.md).
    capture_features: bool = False
    capture_max_bytes: int | None = None
    # Set by a caller whose run id is made from the agents, the source, the options and the fault
    # spec (a sweep's cells): what the folder's run.json does not say (an earlier coperceive wrote
    # it) is taken as made with these. What run.json does record is still compared.
    run_id_names_request: bool = False


@dataclass(frozen=True)
class SceneOutcome:
    scene_id: str
    frames: int
    boxes: int
    cached: bool
    error: str | None = None


@dataclass(frozen=True)
class BatchReport:
    completed: tuple[str, ...]
    skipped: tuple[str, ...]
    failed: tuple[str, ...]
    frames_run: int
    cache_hits: int
    boxes: int
    status: str  # complete | partial
    reason: str | None
    scenes: tuple[SceneOutcome, ...] = ()
    # Scenes of a repaired run answered from the cache without the diagnostics of this
    # repair (``perturbed/<scene>/repair.json`` is then absent, never another run's).
    repair_missing: tuple[str, ...] = ()
    # Scenes that were computed again although the cache has boxes for them: those belong to
    # another preparation of the scene, or do not say to which.
    cache_outdated: tuple[str, ...] = ()
    # One line about feature capture, only for a run that asked for it.
    features: str | None = None
    # One line about missing fusion weights, only when this invocation stored maps without them.
    weights_missing: str | None = None
    # One line about transmitted-feature sizes, only when this invocation wrote some.
    transmitted: str | None = None
    # Finished scenes were skipped, and run.json does not say with which agents they were made.
    agents_unknown: bool = False
    # The same for the source, only for a model with several.
    source_unknown: bool = False

    @property
    def stopped(self) -> bool:
        """The run was asked to stop before it had ended (``run_batch``'s ``stops``)."""
        return self.status != "complete" and self.reason == _STOPPED

    @property
    def exit_code(self) -> int:
        """§Exit codes: 0 complete, 4 timeout or cancel, 3 anything else partial."""
        if self.status == "complete":
            return EXIT_OK
        if self.reason is not None and self.reason.startswith(("timeout", "cancelled")):
            return EXIT_TIMEOUT
        return EXIT_PROTOCOL


class SceneCacheLike(Protocol):
    """What batch mode asks of a cache (``coperceive.models.cache.SceneCache``)."""

    @property
    def outdated(self) -> Collection[str]: ...

    def lookup(
        self,
        scene: Scene,
        *,
        environment: Mapping[str, str],
        manifest_sha256: str,
        options: Mapping[str, object],
        fingerprint: Mapping[str, str],
    ) -> tuple[TimedResult, ...] | None: ...

    def store(
        self,
        scene: Scene,
        *,
        environment: Mapping[str, str],
        manifest_sha256: str,
        options: Mapping[str, object],
        fingerprint: Mapping[str, str],
        inputs: Sequence[InputFile],
        results: Sequence[TimedResult],
        artifacts: Path | None,
        skip_artifacts: Collection[str] = (),
    ) -> Path: ...

    def code_of(self, scene: Scene, environment: Mapping[str, str]) -> CodeState: ...


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def run_meta_for(
    manifest: Manifest,
    spec: ModelSpec,
    *,
    run_id: str,
    created_utc: str,
    provenance: Mapping[str, object],
) -> RunMeta:
    """§Provenance's ``model`` and ``notes`` rules on top of the model's ``outputs``."""
    notes = [manifest.licence.notice]
    if manifest.licence.citation:
        notes.append(manifest.licence.citation)
    if manifest.notes:
        notes.append(manifest.notes)
    return RunMeta(
        run_id=run_id,
        model=f"{manifest.name} {spec.key} {manifest.version}",
        score_note=spec.outputs.score_note,
        categories=spec.outputs.categories,
        sources=spec.outputs.sources,
        created_utc=created_utc,
        notes=" | ".join(notes),
        provenance=dict(provenance),
    )


def _gpu_model(environment: Mapping[str, str], parent_env: Mapping[str, str]) -> str | None:
    """The GPU model name from ``hello.environment.gpu``, or ``nvidia-smi`` when
    ``CUDA_VISIBLE_DEVICES`` is set in the parent environment; ``None`` on CPU."""
    reported = environment.get("gpu")
    if reported:
        return reported
    if not parent_env.get("CUDA_VISIBLE_DEVICES"):
        return None
    try:
        done = subprocess.run(
            ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
    except OSError:
        return None
    if done.returncode != 0:
        return None
    first = done.stdout.strip().splitlines()
    return first[0].strip() if first and first[0].strip() else None


def provenance_json(
    manifest: Manifest,
    spec: ModelSpec,
    environment: Mapping[str, str],
    git_commit: str | None,
    *,
    started_utc: str,
    ended_utc: str,
    status: str,
    completed: Sequence[str],
    reason: str | None,
    options: Mapping[str, object],
    cache_hits: int,
    frames_run: int,
    dependencies: Mapping[str, Mapping[str, str]],
    boxes_written: int = 0,
    timings: Mapping[str, float],
    parent_env: Mapping[str, str],
    checkpoint: CheckpointInfo | None = None,
    gpu: str | None = None,
    perturbation: Mapping[str, object] | None = None,
    eval_protocol: str | None = None,
    plugin_python: Path | None = None,
    eval_noise: str | None = None,
    trained_with_noise: Mapping[str, object] | None = None,
    trained_with_noise_reported: bool = False,
    loaded_model: str | None = None,
    repair: Mapping[str, object] | None = None,
    feature_capture: Mapping[str, object] | None = None,
    code_commit: Mapping[str, object] | None = None,
    transmitted_features: Mapping[str, object] | None = None,
    agents: Mapping[str, object] | None = None,
    source: Mapping[str, object] | None = None,
    other_settings: Collection[str] = (),
    coperceive_code: CodeState | None = None,
) -> dict[str, object]:
    """Every key of spec §Provenance (``plugin_python`` only when it was given;
    ``eval_noise``, ``trained_with_noise`` and ``loaded_model`` only when the child
    reported them, ``trained_with_noise`` possibly as null; ``repair`` only with --repair;
    ``feature_capture`` only for a run with stored features or one that asked for them;
    ``slurm_array`` only inside a Slurm job, null when the job is not a task of a job array;
    ``transmitted_features`` only for a run with a scene whose sizes the child reported;
    ``code_commit`` only when the child's ``hello`` carried it, possibly as null:
    ``code_commit`` is ``{"code_commit": ...}`` then, else empty or ``None``; ``agents`` and
    ``source`` in the same form, only when they hold for every finished scene of the run folder;
    ``scenes_with_other_settings`` only when it names a scene)."""
    body: dict[str, object] = {
        "checkpoint": checkpoint.as_json() if checkpoint is not None else None,
        "plugin": manifest.name,
        "plugin_version": manifest.version,
        "model": spec.key,
        "manifest_sha256": manifest_sha256(manifest),
        "environment": dict(environment),
        "git_commit": git_commit,
        "coperceive_version": coperceive_version(),
        **(coperceive_code or CodeState()).provenance(),
        "host": socket.gethostname(),
        "gpu": gpu if gpu is not None else _gpu_model(environment, parent_env),
        "started_utc": started_utc,
        "ended_utc": ended_utc,
        "status": status,
        "completed_scenes": list(completed),
        "reason": reason,
        "options": dict(options),
        "cache_hits": cache_hits,
        "frames_run": frames_run,
        # Rows written to boxes.parquet in this invocation: a job checks for boxes.parquet
        # only when this is above zero (a run whose scenes have no boxes writes none).
        "boxes_written": boxes_written,
        "timings": dict(timings),
        "dependencies": {k: dict(v) for k, v in dependencies.items()},
        "slurm_job_id": parent_env.get("SLURM_JOB_ID"),
    }
    if parent_env.get("SLURM_JOB_ID"):
        body["slurm_array"] = _slurm_array(parent_env)
    if agents:
        body["agents"] = agents.get("agents")
    if source:
        body["source"] = source.get("source")
    if other_settings:
        body[OTHER_SETTINGS] = sorted(other_settings)
    if perturbation is not None:
        body["perturbation"] = dict(perturbation)
    if repair is not None:
        body["repair"] = dict(repair)
    if eval_protocol is not None:
        body["eval_protocol"] = eval_protocol
    if eval_noise is not None:
        body["eval_noise"] = eval_noise
    if trained_with_noise_reported or trained_with_noise is not None:
        body["trained_with_noise"] = (
            dict(trained_with_noise) if trained_with_noise is not None else None
        )
    if loaded_model is not None:
        body["loaded_model"] = loaded_model
    if plugin_python is not None:
        body["plugin_python"] = str(plugin_python)
    if feature_capture is not None:
        body["feature_capture"] = dict(feature_capture)
    if transmitted_features is not None:
        body["transmitted_features"] = dict(transmitted_features)
    if code_commit:
        body["code_commit"] = code_commit.get("code_commit")
    return body


def _slurm_array(parent_env: Mapping[str, str]) -> dict[str, object] | None:
    """The job array this process is a task of, as Slurm names it to each task: the array's
    job number and the task's index. ``None`` in a single job, which a run made before this
    was recorded cannot say (it has no such key)."""
    job, task = (parent_env.get(f"SLURM_ARRAY_{name}_ID", "") for name in ("JOB", "TASK"))
    if not all(value.isascii() and value.isdigit() for value in (job, task)):
        return None
    return {"job_id": job, "task_id": int(task)}


def _keep_job(provenance: dict[str, object], stored: Mapping[str, object] | None) -> None:
    """For a run that only skipped finished scenes (scoring a sweep whose cells a job array
    ran): the job that made their boxes, as the stored run names it, not this process's. No
    job when the stored run does not say how its boxes were made (imported boxes)."""
    stored = stored or {}
    provenance["slurm_job_id"] = stored.get("slurm_job_id")
    provenance.pop("slurm_array", None)
    if "slurm_array" in stored:
        provenance["slurm_array"] = stored["slurm_array"]


def _restored_code_commit(
    provenance: Mapping[str, object] | None, effective: Mapping[str, object]
) -> dict[str, object]:
    """``code_commit`` from the stored run for a run that starts no child, only when that run
    had the same effective options (the code folder is one of them); never invented."""
    if provenance is None or "code_commit" not in provenance:
        return {}
    if provenance.get("options") != dict(effective):
        return {}
    commit = provenance["code_commit"]
    if commit is not None and not isinstance(commit, str):
        return {}
    return {"code_commit": commit}


# The dot keeps them apart from a model's own option: an option name is [a-z0-9_-]+.
_AGENTS_KEY = "run.agents"
_SOURCE_KEY = "run.source"


def _cache_options(
    effective: Mapping[str, object],
    agent_ids: Sequence[str],
    perturbation: PerturbationSpec | None,
    repair: ActiveRepair | None = None,
    source: str | None = None,
) -> Mapping[str, object]:
    """What a cached scene is compared on: the options, the agents the model was asked for in
    that scene, the fault spec, the repair method with its version and options, and the
    ``source`` of a model that has several (``None`` for a model with one).

    An entry of an earlier coperceive has no agents, and no source for a model with several. It
    is never used: nothing in it says whether it holds the boxes of all agents or of some, or
    of which source."""
    out: dict[str, object] = {**effective, _AGENTS_KEY: list(agent_ids)}
    if source is not None:
        out[_SOURCE_KEY] = source
    if perturbation is not None:
        out["perturbation"] = perturbation.to_json()
    if repair is not None:
        out["repair"] = repair.record()
    return out


def _write_repair(
    path: Path, scene: Scene, ego: str | None, agent_ids: Sequence[str], repair: ActiveRepair
) -> None:
    document = repair_document(scene, ego or agent_ids[0], repair)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def _kept_repair(
    path: Path, scene_id: str, repair: ActiveRepair | None, *, same_agents: bool
) -> bool:
    """For a scene answered from the cache: whether ``path`` holds this repair's diagnostics.

    The file stays only when it is of this scene, its ``repair`` equals this run's record and
    the run that left it had the ``same_agents``; any other one (of another method, version or
    options, or of a repaired run when this one has no repair) is removed, so it never
    describes boxes it did not make."""
    if repair is None or not same_agents:
        path.unlink(missing_ok=True)
        return repair is None
    raw: object = None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    if isinstance(raw, Mapping):
        document = cast(Mapping[str, object], raw)
        if document.get("scene_id") == scene_id and document.get("repair") == repair.record():
            return True
    path.unlink(missing_ok=True)
    return False


def _refusal(
    run_id: str, written: str, asked: str, these: str, way_out: str | None = None
) -> BatchError:
    """Another request for a finished run: what differs, and what to do."""
    way_out = way_out or (
        f"Use --force to run its scenes again with {these}, or choose another --run-id"
    )
    return BatchError(f"run {run_id!r} {written}, and this run is asked {asked}. {way_out}")


def _check_stored_repair(
    stored: Mapping[str, object] | None,
    repair: ActiveRepair | None,
    run_id: str,
    *,
    force: bool,
    way_out: str | None = None,
) -> None:
    """Refuses to add to a run written with another repair (or none) unless ``force``: its
    finished scenes would be skipped and then recorded under this run's ``provenance.repair``."""
    if stored is None or force:
        return
    before = stored.get("repair")
    now = None if repair is None else repair.record()
    if before == now:
        return

    def told(record: object) -> str:
        if record is None:
            return "without --repair"
        return f"with the repair {json.dumps(record, sort_keys=True)}"

    raise _refusal(run_id, f"was written {told(before)}", told(now), "this setting", way_out)


def _asked_agents(options: RunOptions) -> list[str] | None:
    """``provenance.agents``: the ids of ``--agents``, sorted and each once (their order never
    changes a run), or ``None`` for the model's own choice."""
    return None if options.agent_ids is None else sorted(set(options.agent_ids))


def _finished_scenes(run_dir: Path) -> frozenset[str]:
    return frozenset(path.parent.name for path in run_dir.glob(f"*/{BOXES_FILE}"))


def _check_stored_request(
    stored: Mapping[str, object] | None,
    key: str,
    asked: object,
    options: RunOptions,
    finished: Collection[str],
    run_id: str,
    *,
    named: bool,
    these: str,
    way_out: str | None,
) -> bool:
    """Whether every finished scene of the run folder was made with ``asked``, the agents or the
    source (``key``) of this run.

    Without ``force`` the finished scenes are skipped, so a value that differs from the recorded
    one is refused, and so is one the command ``named`` on a folder that does not say what it was
    made with. A command that names none is accepted there, still as unknown: the caller warns
    (``BatchReport.agents_unknown``, ``source_unknown``). ``way_out`` replaces the end of the
    refusal: what to do."""
    if not finished:
        return True
    known = stored is not None and key in stored
    before = stored[key] if stored is not None and known else None
    if known and before == asked:
        return True
    if not known and options.run_id_names_request:
        return True
    if options.force or (not known and not named):
        return False

    def told(value: object) -> str:
        if value is None:
            return f"without --{key}"
        return f"with --{key} {value if isinstance(value, str) else json.dumps(value)}"

    written = (
        f"was written {told(before)}"
        if known
        else f"does not record which {key} its finished scenes were made with"
    )
    raise _refusal(run_id, written, told(asked), these, way_out)


def _check_stored_agents(
    stored: Mapping[str, object] | None,
    options: RunOptions,
    finished: Collection[str],
    run_id: str,
    way_out: str | None = None,
) -> bool:
    asked = _asked_agents(options)
    return _check_stored_request(
        stored,
        "agents",
        asked,
        options,
        finished,
        run_id,
        named=asked is not None,
        these="these agents",
        way_out=way_out,
    )


def _check_stored_source(
    stored: Mapping[str, object] | None,
    spec: ModelSpec,
    options: RunOptions,
    finished: Collection[str],
    run_id: str,
    way_out: str | None = None,
) -> bool:
    """A model with one source can have made its boxes with no other, recorded or not."""
    return len(spec.outputs.sources) == 1 or _check_stored_request(
        stored,
        "source",
        _source(spec, options.source),
        options,
        finished,
        run_id,
        named=options.source is not None,
        these="this source",
        way_out=way_out,
    )


def _check_stored_settings(
    stored: Mapping[str, object] | None,
    spec: ModelSpec,
    effective: Mapping[str, object],
    repair: ActiveRepair | None,
    options: RunOptions,
    finished: frozenset[str],
    run_dir: Path,
    way_out: str | None = None,
) -> frozenset[str]:
    """The finished scenes that this run's record will not describe until they are run again.

    ``run.json`` has one model, set of options, fault spec and repair. Without ``force`` the
    finished scenes are skipped, so another model, options or faults than recorded are refused
    (``_check_stored_repair`` does the same for the repair). With it, the scenes not run yet were
    made with the earlier settings; ``provenance.scenes_with_other_settings`` names them, and a
    later run that would skip one of them is refused."""
    if not finished:
        return frozenset()
    run_id = run_dir.name
    raw = stored.get(OTHER_SETTINGS) if stored is not None else None
    named = cast("list[object]", raw) if isinstance(raw, list) else []
    marked = finished & {scene_id for scene_id in named if isinstance(scene_id, str)}
    fault_file = (run_dir / FAULT_FILE).is_file()
    change = changed_settings(stored, spec, effective, options.perturbation, fault_file=fault_file)
    if stored is None and options.run_id_names_request:
        change = None
    if options.force:
        recorded = None if stored is None else stored.get("repair")
        same = recorded == (None if repair is None else repair.record())
        return marked if stored is not None and change is None and same else finished
    if change is not None:
        raise _refusal(run_id, *change, "these settings", way_out)
    kept = marked if options.scene_ids is None else marked & set(options.scene_ids)
    if kept:
        way_out = way_out or (
            "Use --force to run its scenes again with these settings, or choose another --run-id"
        )
        raise BatchError(
            f"run {run_id!r} holds scenes that its run.json does not describe, kept from an "
            "earlier command with another model or other options, faults or repair: "
            f"{', '.join(sorted(kept))}. "
            f"{way_out}"
        )
    return marked


def _other_preparation(
    run_dir: Path, scenes: Mapping[str, Path], fingerprint: Fingerprint
) -> tuple[list[str], list[str]]:
    """Of ``scenes`` (scene id -> folder), the finished ones of the run whose boxes were computed
    from another ``sensors`` digest than the scene has now, and those whose file does not say
    from what. Other labels alone refuse no run: no plugin is sent them, and ``eval run`` says so
    when it scores the boxes."""
    changed: list[str] = []
    unknown: list[str] = []
    for scene_id, scene_dir in scenes.items():
        if not (run_dir / scene_id / BOXES_FILE).is_file():
            continue
        recorded = read_recorded_scene(run_dir.parent, run_dir.name, scene_id)
        if recorded is None:
            unknown.append(scene_id)
        elif recorded["sensors"] != fingerprint(scene_dir)["sensors"]:
            changed.append(scene_id)
    return changed, unknown


def check_stored_scenes(
    run_dir: Path,
    scenes: Mapping[str, Path],
    fingerprint: Fingerprint,
    way_out: str | None = None,
    *,
    unrecorded_ok: bool = False,
) -> None:
    """Refuses to keep the boxes of a finished scene that was prepared again after them: they
    would stand for a scene that the model never saw. ``unrecorded_ok`` is for a command that
    only scores: like ``eval run``, it takes boxes that do not say."""
    changed, unknown = _other_preparation(run_dir, scenes, fingerprint)
    said: list[str] = []
    if changed:
        said.append(
            f"run {run_dir.name!r} has finished scenes that were prepared again with other "
            "sensor data, poses, calibration or manifest entries after this run computed them: "
            f"{', '.join(changed)}."
        )
    if unknown and not unrecorded_ok:
        said.append(
            f"run {run_dir.name!r} has finished scenes whose boxes do not record the scene they "
            "were computed from (an earlier coperceive or another tool wrote them), so it is "
            f"not known whether the scene was prepared again since: {', '.join(unknown)}."
        )
    if said:
        way_out = way_out or (
            "Use --force to compute these scenes again, or choose another --run-id"
        )
        raise BatchError(f"{' '.join(said)} {way_out}")


def _check_job_fault_file(run_dir: Path, options: RunOptions) -> None:
    """A run without faults takes an earlier fault spec out of its folder; a job cannot, and
    readers would take that spec for the job's, whose run.json names none."""
    path = run_dir / FAULT_FILE
    if options.perturbation is None and path.is_file():
        raise BatchError(
            f"run {run_dir.name!r} has a {FAULT_FILE}, left by an earlier command with faults, "
            "and this run is asked without --perturb. A Slurm job cannot remove that file, and "
            "its scenes would be taken for scenes with those faults. Choose another --run-id, or "
            f"move {path} away"
        )


def check_job_run(
    scenes_root: Path,
    out_root: Path,
    run_id: str,
    spec: ModelSpec,
    options: RunOptions,
    *,
    manifest_digest: str,
) -> tuple[str, ...]:
    """The checks of a run id that has finished scenes, for a Slurm job before its script is
    written: the agents, the source, the repair, the model, its options, the fault spec, and
    for the scenes the job runs whether they were prepared again since.
    Returns which of ``agents`` and ``source`` the folder does not record; the caller warns.

    The job stages this folder and goes on with it, so without ``--force`` it would refuse
    another manifest too. With ``--force`` it starts from an empty folder and copies its
    run.json over the one here. That is no way out of the other checks: a scene the job does
    not run, or that fails in it, would keep its boxes under the job's record."""
    run_dir = out_root / run_id
    finished = _finished_scenes(run_dir)
    if not finished:
        _check_job_fault_file(run_dir, options)
        return ()
    stored = _stored_provenance(out_root, run_id, manifest_digest, force=options.force)
    way_out = (
        "A Slurm job replaces run.json, which also stands for the scenes already there, so "
        "--slurm refuses this with --force too. Choose another --run-id, or move "
        f"{run_dir} away"
    )
    # Whatever scenes the job selects, its record then stands for all of them.
    planned = replace(options, force=False, scene_ids=None)
    same_agents = _check_stored_agents(stored, planned, finished, run_id, way_out)
    same_source = _check_stored_source(stored, spec, planned, finished, run_id, way_out)
    repair = _activate_repair(spec, planned)
    _check_stored_repair(stored, repair, run_id, force=False, way_out=way_out)
    effective = check_options(spec, planned.options)
    resolve_checkpoint_option(spec, effective)
    _check_stored_settings(stored, spec, effective, repair, planned, finished, run_dir, way_out)
    _check_job_fault_file(run_dir, options)
    directories = {path.name: path for path in scene_directories(scenes_root)}
    wanted = directories if options.scene_ids is None else dict.fromkeys(options.scene_ids)
    staged = {name: directories[name] for name in wanted if name in directories}
    check_stored_scenes(run_dir, staged, fingerprint_once(), way_out)
    known = {"agents": same_agents, "source": same_source}
    return tuple(key for key, same in known.items() if not same)


def _activate_repair(spec: ModelSpec, options: RunOptions) -> ActiveRepair | None:
    """The run's repair method with checked options, refused before anything is written."""
    if options.repair is None:
        return None
    try:
        return activate(
            options.repair,
            perturbed=options.perturbation is not None,
            modalities=spec.inputs.modalities,
        )
    except RepairError as exc:
        raise BatchError(str(exc)) from None


def _write_perturbation(directory: Path, spec: PerturbationSpec) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / FAULT_FILE).write_text(
        json.dumps(spec.to_json(), indent=2) + "\n", encoding="utf-8"
    )


def _check_fault_agents(
    directories: Mapping[str, Path],
    selected: Sequence[str],
    spec: ModelSpec,
    options: RunOptions,
    run_dir: Path,
    effective: Mapping[str, object],
) -> None:
    """Refuse a fault spec that a scene of this run cannot honour.

    Called before anything is written or started, for every selected scene that will run,
    so a wrong agent or sensor id, or a scene without an ego for the model, never leaves a
    run with some scenes done. The scenes are read without their sweeps. A spec without
    per-agent faults on a model without an ego rule cannot be refused, so nothing is read.
    """
    perturbation = options.perturbation
    if perturbation is None or (not perturbation.agents and spec.inputs.ego is None):
        return
    for scene_id in selected:
        if (run_dir / scene_id / BOXES_FILE).is_file() and not options.force:
            continue
        scene = read_scene(directories[scene_id], points=False)
        agent_ids = select_agents(scene, spec, options.agent_ids)
        # The one ego rule of a faulted run (coperceive.models.faults.fault_ego).
        ego = _fault_ego(scene, spec, agent_ids, effective)
        if ego is not None:
            check_agents(scene, perturbation, ego)


def _fault_ego(
    scene: Scene, spec: ModelSpec, agent_ids: Sequence[str], effective: Mapping[str, object]
) -> str | None:
    try:
        return fault_ego(scene, spec, agent_ids, effective)
    except FaultRefused as exc:
        raise BatchError(str(exc)) from None


def select_agents(
    scene: Scene, spec: ModelSpec, requested: Sequence[str] | None
) -> tuple[str, ...]:
    """The requested agents, or every agent whose type the model runs on, in scene order."""
    if requested is not None:
        known = {agent.agent_id for agent in scene.agents}
        missing = [a for a in requested if a not in known]
        if missing:
            raise BatchError(f"scene {scene.scene_id} has no agent {missing[0]!r}")
        wanted = set(requested)
        return tuple(a.agent_id for a in scene.agents if a.agent_id in wanted)
    kinds = spec.inputs.agents
    return tuple(a.agent_id for a in scene.agents if kinds is None or a.agent_type.value in kinds)


def asked_outputs(
    scene: Scene,
    spec: ModelSpec,
    agent_ids: Sequence[str],
    source: str,
    effective: Mapping[str, object],
    rows: Sequence[PredictionBox],
) -> tuple[tuple[str, str], ...] | None:
    """The outputs the model was asked for in this scene, whether or not it found a box
    (docs/spec/predictions.md, The recorded outputs): what ``boxes.parquet`` records.

    ``agent_ids`` are the run's agents of the scene, in scene order, and ``rows`` the scene's
    boxes. A fused output is the ego's, by the one ego rule (``fault_ego``) among the agents of
    the type the model reports boxes for, and that of every other agent the model gave a fused
    box. Any other source is asked of each agent of a type
    the model reports boxes for that has one of the sensors it reads. Of a model that reads raw
    files that is every such agent: the files are not looked for here.
    ``None`` when the rule finds no ego and there is no box: nothing says whose output it is."""
    from coperceive.evaluation.evaluate import SOURCE_FUSED

    fixed = spec.outputs.agent
    types = {agent.agent_id: agent.agent_type.value for agent in scene.agents}
    if source != SOURCE_FUSED:
        kinds = spec.inputs.agents if fixed == "request" else (fixed,)
        seeing = {sensor.agent_id for sensor in selected_sensors(scene, spec, agent_ids)}
        return tuple(
            (agent_id, source)
            for agent_id in agent_ids
            if (kinds is None or types[agent_id] in kinds)
            and (agent_id in seeing or spec.inputs.raw)
        )
    if fixed != "request":  # the ego is one of these, whichever agent the run lists first
        agent_ids = [agent_id for agent_id in agent_ids if types[agent_id] == fixed]
    owners = [row.agent_id for row in rows if row.source == source]
    if not agent_ids:
        return tuple((agent_id, source) for agent_id in dict.fromkeys(owners))
    try:
        ego = fault_ego(scene, spec, agent_ids, effective)
    except FaultRefused:
        ego = None
    if ego is not None:
        owners.insert(0, ego)
    return tuple((agent_id, source) for agent_id in dict.fromkeys(owners)) or None


def check_agent_list(options: RunOptions) -> None:
    """An empty list is no request: it would run no agent here, and in a job every agent."""
    if options.agent_ids == ():
        raise BatchError(
            "--agents names no agent. Give agent ids separated by commas, or leave --agents out "
            "to run every agent of a type the model takes"
        )


def _source(spec: ModelSpec, requested: str | None) -> str:
    names = [name for name, _ in spec.outputs.sources]
    if requested is None:
        return names[0]
    if requested not in names:
        raise BatchError(f"source {requested!r} is not one of {', '.join(names)}")
    return requested


def resolve_checkpoint_option(spec: ModelSpec, effective: dict[str, object]) -> str | None:
    """Make the declared checkpoint option an absolute path, in place, and return it.

    The child's cwd is its work directory, so a relative ``--option checkpoint=FILE`` is
    resolved against the parent's cwd here and the child receives the absolute path.
    Returns ``None`` for a model without a ``checkpoint:`` key or an unset option.
    """
    checkpoint = spec.checkpoint
    if checkpoint is None:
        return None
    value = effective.get(checkpoint.option)
    if not isinstance(value, str) or not value:
        return None
    resolved = str(Path(value).expanduser().resolve())
    effective[checkpoint.option] = resolved
    return resolved


def require_checkpoint(spec: ModelSpec, effective: dict[str, object]) -> str | None:
    """Resolve and check the declared checkpoint option; ``None`` when the model declares none.

    The value is a path to the file the worker hashes at ``hello``; an empty value would
    start a child that cannot report a checkpoint digest, so it is a user error here.
    """
    checkpoint = spec.checkpoint
    if checkpoint is None:
        return None
    value = effective.get(checkpoint.option)
    if not isinstance(value, str) or not value:
        raise BatchError(
            f"model {spec.key} needs --option {checkpoint.option}=FILE (declared by "
            f"models.{spec.key}.checkpoint in the manifest)"
        )
    resolved = resolve_checkpoint_option(spec, effective)
    if resolved is None or not Path(resolved).is_file():
        raise BatchError(f"model {spec.key}: --option {checkpoint.option}={value!r} is not a file")
    return resolved


# What run.json says when the run was asked to stop, and until the run has written how it ended
# (a process that is killed leaves that text).
_STOPPED = "cancelled: the run was asked to stop before it had ended (a time limit or a cancel)"
_NOT_ENDED = "cancelled: the run has not ended, or it was ended before it could write how"
# After a stop the child gets this long for ``bye``, then again for SIGTERM: what ended the run
# will soon kill it, and the finished scenes still have to be copied.
_STOPPED_GRACE_S = 5.0


class _Stop(Exception):
    """Ends the run: the child is gone, misbehaved, the run timed out or was asked to stop."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class _SceneFailed(Exception):
    """Fails this scene; the run goes on with the next one."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class _SceneRun:
    """What one scene produced before it was written."""

    def __init__(self) -> None:
        self.rows: list[PredictionBox] = []
        self.results: list[TimedResult] = []
        self.inputs: dict[str, InputFile] = {}
        self.frames = 0
        self.timings: dict[str, float] = {}
        # Only the keys the child's configured carried: eval_noise, trained_with_noise,
        # loaded_model.
        self.noise: dict[str, object] = {}


def check_capture(spec: ModelSpec, options: RunOptions) -> None:
    """Refuse feature-capture options that cannot be honoured, before anything is written:
    by ``model run`` here and when a job that runs it is planned."""
    if options.capture_max_bytes is not None and (
        not options.capture_features or options.capture_max_bytes < 1
    ):
        raise BatchError(
            "--capture-max-bytes needs --capture-features and a whole number of bytes above 0"
        )
    if options.capture_features and FEATURES_DIR in spec.outputs.artifacts:
        raise BatchError(
            f"model {spec.key} declares an artefact named {FEATURES_DIR!r}, the folder feature "
            "capture uses in the work directory. Run it without --capture-features, or rename "
            "the artefact in the plugin's manifest."
        )


def run_batch(
    manifest: Manifest,
    scenes_root: Path,
    out_root: Path,
    run_id: str,
    options: RunOptions,
    *,
    created_utc: str,
    cache: SceneCacheLike | None = None,
    parent_env: Mapping[str, str] | None = None,
    fingerprint: Fingerprint | None = None,
    unrecorded_ok: bool = False,
    stops: Sequence[int] = (),
) -> BatchReport:
    """Run ``manifest``'s model over the scenes and write ``<out_root>/<run_id>``.

    ``fingerprint`` is :func:`~coperceive.scene_fingerprint.fingerprint_once` of a caller that
    runs the same scenes more than once; ``unrecorded_ok`` as in :func:`check_stored_scenes`.
    ``stops`` is the list of a ``noted_stops`` block the caller is in: once it holds a signal
    the run ends as ``partial`` with its finished scenes, and the scene it was in is dropped."""
    env: dict[str, str] = dict(os.environ if parent_env is None else parent_env)
    check_run_id(run_id)
    check_agent_list(options)
    if options.eval_protocol not in (None, "default", "legacy"):
        raise BatchError(
            f"model run --protocol must be default or legacy, got {options.eval_protocol!r}"
        )
    spec = select_model(manifest, options.model)
    check_capture(spec, options)
    if options.perturbation is not None:
        try:
            # Before anything is written or any child starts. The warning for a manifest
            # that does not declare its frame inputs is the caller's to print, once.
            check_fault_target(manifest, spec)
        except FaultRefused as exc:
            raise BatchError(str(exc)) from None
    effective = check_options(spec, options.options)
    repair = _activate_repair(spec, options)
    declared_checkpoint = require_checkpoint(spec, effective)
    source = _source(spec, options.source)
    if manifest.environment.kind == "container":
        raise BatchError("environment.container is not implemented in this version")
    if spec.inputs.raw and options.raw_root is None:
        raise BatchError(f"model {spec.key} needs --raw-root for its raw inputs")
    if manifest.source is None:
        raise BatchError("the manifest must come from a file")
    if options.plugin_python is not None:
        try:
            check_plugin_python(options.plugin_python)
        except ModelSpecError as exc:
            raise BatchError(str(exc)) from None
    digest = manifest_sha256(manifest)
    plugin_dir = manifest.source.parent
    work_dir = options.work_dir or (out_root / ".work" / run_id)
    frame_timeout = options.frame_timeout_s or spec.resources.frame_timeout_s
    run_timeout = options.run_timeout_s or spec.resources.run_timeout_s
    deadline = time.monotonic() + run_timeout if run_timeout else None
    stored = _stored_provenance(out_root, run_id, digest, force=options.force)
    _check_stored_repair(stored, repair, run_id, force=options.force)
    finished = _finished_scenes(out_root / run_id)
    same_agents = _check_stored_agents(stored, options, finished, run_id)
    same_source = _check_stored_source(stored, spec, options, finished, run_id)
    other_settings = _check_stored_settings(
        stored, spec, effective, repair, options, finished, out_root / run_id
    )
    if finished and not options.force:
        options = replace(options, perturbation=recorded_fault(stored, options.perturbation))
    cached_source = source if len(spec.outputs.sources) > 1 else None
    # Feature capture: only for a run that asks for it, or whose folder holds scenes stored
    # with it (the store starts from those, so the budget and run.json cover them all).
    earlier: object = stored.get("feature_capture") if stored is not None else None
    features: FeatureStore | None = None
    if options.capture_features or isinstance(earlier, Mapping):
        features = FeatureStore(
            out_root / run_id,
            work_dir,
            spec.key,
            requested=options.capture_features,
            max_bytes=options.capture_max_bytes or DEFAULT_MAX_BYTES,
            stored=cast("Mapping[str, object]", earlier) if isinstance(earlier, Mapping) else None,
        )
    # The bytes of features the agents transmitted, for a child that reports them.
    transmitted = TransmittedStore(out_root / run_id, stored)
    # Filled when a child is first needed: a run served from the cache runs no dependency.
    dependencies: dict[str, dict[str, str]] = {}
    if cache is None and options.cache:
        cache = SceneCache(out_root / run_id, plugin=manifest.name, model=spec.key)
    directories = {path.name: path for path in scene_directories(scenes_root)}
    if options.scene_ids is None:
        selected = list(directories)
    else:
        selected = list(dict.fromkeys(options.scene_ids))
    for scene_id in selected:
        if scene_id not in directories:
            raise BatchError(f"no scene directory {scene_id!r} under {scenes_root}")
    chosen = {scene_id: directories[scene_id] for scene_id in selected}
    fingerprint = fingerprint or fingerprint_once()
    if not options.force:
        check_stored_scenes(out_root / run_id, chosen, fingerprint, unrecorded_ok=unrecorded_ok)

    _check_fault_agents(directories, selected, spec, options, out_root / run_id, effective)
    if options.perturbation is not None:
        _write_perturbation(out_root / run_id, options.perturbation)
        _write_perturbation(work_dir / "inputs", options.perturbation)
    elif options.force or not finished:
        # Readers take this copy for the run's fault spec when run.json names none. A run that
        # keeps finished scenes has none here, or was refused above.
        (out_root / run_id / FAULT_FILE).unlink(missing_ok=True)
    started = time.monotonic()
    completed: list[str] = []
    skipped: list[str] = []
    failed: list[str] = []
    repair_missing: list[str] = []
    cache_outdated: list[str] = []
    outcomes: list[SceneOutcome] = []
    counters = {"frames": 0, "hits": 0, "boxes": 0}
    reported: dict[str, float] = {}  # the child's own timings (conversion_s, inference_s, ...)
    status = "complete"
    reason: str | None = None
    child: PluginProcess | None = None
    checked_hello = False  # the child started and named the checkpoint it should
    # The environment of the run that filled this run directory lets the cache answer a
    # scene before any child exists, but its checkpoint digest is recomputed from the file
    # on disk (re-hashed only when size or mtime changed), never trusted from run.json.
    checkpoint: CheckpointInfo | None = None
    environment: Mapping[str, str] = {}
    # eval_noise / trained_with_noise / loaded_model as last reported, present only when
    # reported. A run that starts no child keeps what the stored run recorded for the same
    # checkpoint.
    noise: dict[str, object] = {}
    if cache is not None and options.cache:
        checkpoint, environment = _verified_environment(stored)
        noise = _restored_noise(stored, checkpoint, options.perturbation)
    git_commit: str | None = None
    # hello.code_commit as reported, present only when reported; restored like ``noise``.
    code: dict[str, object] = {}
    if cache is not None and options.cache:
        code = _restored_code_commit(stored, effective)
    # The coperceive code of this process, and of the run that filled the folder before it.
    own_code, stored_code = running_code(), recorded_code(stored)
    cached_code: list[CodeState] = []
    next_frame_id = 1
    device = "cuda:0" if env.get("CUDA_VISIBLE_DEVICES") else "cpu"

    def meta_now(final_status: str, final_reason: str | None) -> RunMeta:
        wall = time.monotonic() - started
        redone = finished <= set(completed)
        # Only finished scenes that stay so far: their boxes keep the checkpoint they were made
        # with, also when its file has changed since or is gone (a job's copy in its scratch
        # folder), and when this run was stopped, or its plugin failed, before it had another.
        stay = bool(finished) and not options.force
        idle = stay and not completed and not checked_hello
        told, commit = _kept_reports(stored, options.perturbation) if idle else (noise, code)
        # Finished scenes that stay were made by an earlier command, as were those of the cache.
        made_by = own_code
        for earlier in (*cached_code, *(() if redone else (stored_code,))):
            made_by = joined_code(made_by, earlier)
        frames = counters["frames"]
        provenance = provenance_json(
            manifest,
            spec,
            _stored_environment(stored) if idle else environment,
            None if idle else git_commit,
            started_utc=created_utc,
            ended_utc=utc_now(),
            status=final_status,
            completed=sorted((finished | set(completed)) - set(failed)),
            reason=final_reason,
            options=effective,
            cache_hits=counters["hits"],
            frames_run=frames,
            dependencies=dependencies,
            boxes_written=counters["boxes"],
            checkpoint=_recorded_checkpoint(stored) if idle else checkpoint,
            timings=_timings(wall, frames, reported, options.staging_seconds),
            parent_env=env,
            perturbation=None if options.perturbation is None else options.perturbation.to_json(),
            eval_protocol=options.eval_protocol,
            plugin_python=options.plugin_python,
            eval_noise=cast("str | None", told.get("eval_noise")),
            trained_with_noise=cast("Mapping[str, object] | None", told.get("trained_with_noise")),
            trained_with_noise_reported="trained_with_noise" in told,
            loaded_model=cast("str | None", told.get("loaded_model")),
            repair=None if repair is None else repair.record(),
            feature_capture=features.provenance() if features is not None else None,
            code_commit=commit,
            transmitted_features=transmitted.provenance(),
            # With --force the folder can still hold scenes of other agents: those not
            # selected, not reached yet or failed. It then has no one list to record.
            agents={"agents": _asked_agents(options)} if same_agents or redone else None,
            source={"source": source} if same_source or redone else None,
            other_settings=other_settings - set(completed),
            coperceive_code=stored_code if idle else made_by,
        )
        if idle:
            _keep_job(provenance, stored)
        return run_meta_for(
            manifest, spec, run_id=run_id, created_utc=created_utc, provenance=provenance
        )

    def lookup(
        scene: Scene, agent_ids: Sequence[str], prepared: Mapping[str, str]
    ) -> tuple[TimedResult, ...] | None:
        if cache is None or not options.cache or "checkpoint_md5" not in environment:
            return None
        if options.capture_features:
            return None  # features come only from a model that runs: the cache is not read
        return cache.lookup(
            scene,
            environment=environment,
            manifest_sha256=digest,
            options=_cache_options(
                effective, agent_ids, options.perturbation, repair, cached_source
            ),
            fingerprint=prepared,
        )

    def write_scene_run(
        scene: Scene,
        agent_ids: Sequence[str],
        prepared: Mapping[str, str],
        meta: RunMeta,
        rows: Sequence[PredictionBox],
    ) -> None:
        asked = asked_outputs(scene, spec, agent_ids, source, effective, rows)
        write_run(
            out_root,
            run_id,
            meta,
            rows,
            force=options.force,
            scene_ids=(scene.scene_id,),
            outputs=None if asked is None else {scene.scene_id: asked},
            scenes={scene.scene_id: prepared},
        )

    try:
        for scene_id in selected:
            target = out_root / run_id / scene_id / BOXES_FILE
            if target.is_file() and not options.force:
                skipped.append(scene_id)
                outcomes.append(SceneOutcome(scene_id, 0, 0, False))
                continue
            if stops:
                raise _Stop(_STOPPED)
            # The scene is written again: features of an earlier write go, listed or not.
            if features is not None:
                features.forget(scene_id)
            else:
                discard_scene(out_root / run_id, scene_id)
            transmitted.forget(scene_id)
            prepared = fingerprint(directories[scene_id])
            scene = read_scene(directories[scene_id])
            agent_ids = select_agents(scene, spec, options.agent_ids)
            ego: str | None = None
            if options.perturbation is not None:
                ego = _fault_ego(scene, spec, agent_ids, effective)
            if options.perturbation is not None and agent_ids:
                export_perturbed_inputs(
                    scene,
                    options.perturbation,
                    out_root / run_id / "perturbed" / scene_id,
                    ego_agent_id=ego,
                )
            hit = lookup(scene, agent_ids, prepared)
            if hit is None and child is None:
                if spec.depends_on and not dependencies:
                    dependencies.update(
                        _resolve_dependencies(
                            manifest,
                            spec,
                            scenes_root,
                            out_root,
                            run_id,
                            options,
                            work_dir,
                            chosen,
                            fingerprint,
                            created_utc=created_utc,
                            parent_env=env,
                            stops=stops,
                        )
                    )
                child = PluginProcess.start(
                    manifest,
                    spec,
                    plugin_dir=plugin_dir,
                    work_dir=work_dir,
                    parent_env=env,
                    hello_timeout_s=frame_timeout,
                    options=effective,
                    python_override=options.plugin_python,
                    stops=stops,
                )
                environment = child.hello.environment
                git_commit = child.hello.git_commit
                code = (
                    {"code_commit": child.hello.code_commit}
                    if child.hello.code_commit_reported
                    else {}
                )
                restored_md5 = checkpoint.md5 if checkpoint is not None else None
                checkpoint = _check_hello_checkpoint(
                    child, checkpoint, expected=declared_checkpoint
                )
                checked_hello = True
                if checkpoint is None or checkpoint.md5 != restored_md5:
                    noise = {}  # what the stored run recorded is not this checkpoint's
                hit = lookup(scene, agent_ids, prepared)
            if hit is not None and cache is not None:
                cached_code.append(cache.code_of(scene, environment))
            if hit is None and cache is not None and scene_id in cache.outdated:
                cache_outdated.append(scene_id)
            # Partial until the run has ended: a process that is killed writes nothing more.
            meta = meta_now("partial", _NOT_ENDED)
            # Beside frames.json; only ever this run's repair (_kept_repair, _write_repair).
            repair_path = out_root / run_id / "perturbed" / scene_id / REPAIR_FILE
            if hit is not None:
                rows = _rows_of(scene, hit)
                validate_boxes(scene, meta, rows)
                if transmitted.put(scene_sizes(scene_id, hit, agent_ids)):
                    meta = meta_now("partial", _NOT_ENDED)
                write_scene_run(scene, agent_ids, prepared, meta, rows)
                # A scene without selected agents has no frames, so never a repair.json.
                kept = _kept_repair(repair_path, scene.scene_id, repair, same_agents=same_agents)
                if not kept and agent_ids:
                    repair_missing.append(scene_id)
                completed.append(scene_id)
                counters["hits"] += 1
                counters["boxes"] += len(rows)
                outcomes.append(SceneOutcome(scene_id, 0, len(rows), True))
                continue
            assert child is not None
            run = _SceneRun()
            repair_path.unlink(missing_ok=True)  # an earlier run's, until this scene finishes
            if repair is not None:
                repair.frames.clear()
            try:
                _run_scene(
                    child,
                    scene,
                    directories[scene_id],
                    spec,
                    agent_ids=agent_ids,
                    source=source,
                    effective=effective,
                    work_dir=work_dir,
                    options=options,
                    frame_timeout=frame_timeout,
                    deadline=deadline,
                    device=device,
                    first_id=next_frame_id,
                    artifacts=dependencies,
                    out=run,
                    capture=features,
                    fault_ego_id=ego,
                    repair=repair,
                    stops=stops,
                )
            except _SceneFailed as exc:
                if features is not None:
                    features.abandon_scene()
                counters["frames"] += run.frames
                next_frame_id += run.frames
                failed.append(scene_id)
                outcomes.append(SceneOutcome(scene_id, run.frames, 0, False, exc.reason))
                status = "partial"
                if reason is None:
                    prefix = "" if exc.reason.startswith("timeout") else "plugin_error: "
                    reason = prefix + exc.reason
                continue
            finally:
                noise.update(run.noise)  # set at configured, kept even if the scene fails
            counters["frames"] += run.frames
            next_frame_id += run.frames
            for key, value in run.timings.items():
                reported[key] = reported.get(key, 0.0) + value
            # Rebuilt so this scene's run.json already carries what the child reported at
            # configured: if the parent dies before the final write, a cached rerun can restore it.
            meta = meta_now("partial", _NOT_ENDED)
            validate_boxes(scene, meta, run.rows)
            if transmitted.put(scene_sizes(scene_id, run.results, agent_ids)):
                meta = meta_now("partial", _NOT_ENDED)
            if features is not None:
                features.finish_scene()  # run.json lists the scene's features from here on
                meta = meta_now("partial", _NOT_ENDED)
            # A finished scene gets a boxes.parquet even when the model found nothing in it,
            # and the file records whose output that is, so its ground truth counts
            # (docs/eval-spec.md A.0).
            write_scene_run(scene, agent_ids, prepared, meta, run.rows)
            if repair is not None and agent_ids:
                _write_repair(repair_path, scene, ego, agent_ids, repair)
            if cache is not None and options.cache:
                cache.store(
                    scene,
                    environment=environment,
                    manifest_sha256=digest,
                    options=_cache_options(
                        effective, agent_ids, options.perturbation, repair, cached_source
                    ),
                    fingerprint=prepared,
                    inputs=tuple(run.inputs.values()),
                    results=tuple(run.results),
                    artifacts=_artifact_dir(work_dir, spec),
                    skip_artifacts=spec.outputs.transient_artifacts,
                )
            completed.append(scene_id)
            counters["boxes"] += len(run.rows)
            outcomes.append(SceneOutcome(scene_id, run.frames, len(run.rows), False))
    except _Stop as exc:
        status, reason = "partial", exc.reason
        if selected and len(outcomes) < len(selected):
            failed.append(selected[len(outcomes)])
            outcomes.append(SceneOutcome(selected[len(outcomes)], 0, 0, False, exc.reason))
    except (RunnerError, PredictionError, ModelSpecError, TransmittedError) as exc:
        status, reason = "partial", f"plugin_error: {exc}"
        if stops and isinstance(exc, RunnerError):
            # Also when the child was gone first: a cancel can reach both processes.
            reason = _STOPPED
        if selected and len(outcomes) < len(selected):
            failed.append(selected[len(outcomes)])
            outcomes.append(SceneOutcome(selected[len(outcomes)], 0, 0, False, str(exc)))
    finally:
        if child is not None:
            grace = spec.resources.grace_s
            child.close(grace_s=min(grace, _STOPPED_GRACE_S) if stops else grace)
        if features is not None:
            features.abandon_scene()  # a scene that did not complete keeps no features
    write_run(out_root, run_id, meta_now(status, reason), [], force=True)
    block = features.provenance() if features is not None and options.capture_features else None
    return BatchReport(
        completed=tuple(completed),
        skipped=tuple(skipped),
        failed=tuple(failed),
        frames_run=counters["frames"],
        cache_hits=counters["hits"],
        boxes=counters["boxes"],
        status=status,
        reason=reason,
        scenes=tuple(outcomes),
        repair_missing=tuple(repair_missing),
        cache_outdated=tuple(cache_outdated),
        features=(
            describe(
                block,
                budget_reached=features.budget_reached,
                only_skipped=bool(skipped) and not (completed or failed),
            )
            if block is not None and features is not None
            else None
        ),
        weights_missing=features.describe_weights() if features is not None else None,
        transmitted=transmitted.describe(),
        agents_unknown=bool(skipped) and not same_agents,
        source_unknown=bool(skipped) and not same_source,
    )


def _timings(
    wall: float, frames: int, reported: Mapping[str, float], staging: float | None
) -> dict[str, float]:
    """``provenance.timings``: ``staging_s`` from the Slurm job's rsync wall time (0 outside
    one), ``conversion_s`` and ``inference_s`` as the child reported them, ``per_sample_s``
    = ``inference_s`` over the frames the child answered (inference only; a child that
    reports nothing gets the whole wall time over its frames, and the emitter ignores such a
    run), ``wall_s``."""
    out: dict[str, float] = {"staging_s": float(staging or 0.0), "wall_s": wall}
    out.update({key: float(value) for key, value in reported.items()})
    inference = reported.get("inference_s")
    if inference is not None and inference > 0 and frames:
        out["per_sample_s"] = inference / frames
    else:
        out["per_sample_s"] = (wall / frames) if frames else 0.0
    return out


def _resolve_dependencies(
    manifest: Manifest,
    spec: ModelSpec,
    scenes_root: Path,
    out_root: Path,
    run_id: str,
    options: RunOptions,
    work_dir: Path,
    scenes: Mapping[str, Path],
    fingerprint: Fingerprint,
    *,
    created_utc: str,
    parent_env: Mapping[str, str],
    stops: Sequence[int],
) -> dict[str, dict[str, str]]:
    """The directory of every ``depends_on`` artefact, ``{model: {artifact: path}}``.

    ``--artifacts DIR`` names an earlier run's ``<DIR>/<model>/<artifact>``; otherwise the
    artefact is what a run of the dependency model writes under ``<work_dir>/artifacts/``,
    and without it the dependency model runs first (``--no-auto-dependencies`` makes that an
    error). The dependency is its own run, ``<run_id>-<model>``, with its own boxes and
    provenance, in the same work directory. An artefact found there is used only when that run
    computed every one of ``scenes`` as it is now: otherwise the dependency model runs first
    here too (without ``--force`` it refuses a finished scene that changed). What ``--artifacts``
    names is not checked. The path reaches the child only through ``configure.artifacts``
    (Adarsh, 2026-10-19)."""
    found: dict[str, dict[str, str]] = {}
    ran: set[str] = set()
    for dep in spec.depends_on:
        if options.artifacts_dir is not None:
            path = options.artifacts_dir / dep.model / dep.artifact
            if not path.exists():
                missing = f"{dep.model}/{dep.artifact}"
                raise BatchError(f"--artifacts {options.artifacts_dir}: no {missing}")
        else:
            path = work_dir / "artifacts" / dep.model / dep.artifact
            if path.exists() and dep.model not in ran:
                earlier = out_root / f"{run_id}-{dep.model}"
                absent = [name for name in scenes if not (earlier / name / BOXES_FILE).is_file()]
                changed, unknown = _other_preparation(earlier, scenes, fingerprint)
                other = [*absent, *changed, *unknown]
                if other and not options.auto_dependencies:
                    raise BatchError(
                        f"model {spec.key} needs {dep.model}/{dep.artifact}, and run "
                        f"{earlier.name!r} does not show that the one in {work_dir} was computed "
                        f"from these scenes as they are now: {', '.join(other)}. Run {dep.model} "
                        f"again with --run-id {earlier.name}, --work {work_dir} and --force, or "
                        "drop --no-auto-dependencies. To use it unchecked, pass --artifacts "
                        f"{work_dir / 'artifacts'}"
                    )
                if other:
                    _run_dependency(
                        manifest,
                        dep.model,
                        scenes_root,
                        out_root,
                        run_id,
                        options,
                        work_dir,
                        fingerprint=fingerprint,
                        created_utc=created_utc,
                        parent_env=parent_env,
                        stops=stops,
                        fresh=options.force,
                    )
                    ran.add(dep.model)
            if not path.exists():
                if not options.auto_dependencies:
                    needed = f"{dep.model}/{dep.artifact}"
                    raise BatchError(
                        f"model {spec.key} needs {needed}: run {dep.model} first, pass "
                        "--artifacts DIR, or drop --no-auto-dependencies"
                    )
                if dep.model not in ran:
                    _run_dependency(
                        manifest,
                        dep.model,
                        scenes_root,
                        out_root,
                        run_id,
                        options,
                        work_dir,
                        fingerprint=fingerprint,
                        created_utc=created_utc,
                        parent_env=parent_env,
                        stops=stops,
                        fresh=False,
                    )
                    ran.add(dep.model)
                if not path.exists():
                    # Served from the cache, so no child wrote it: run it for real.
                    _run_dependency(
                        manifest,
                        dep.model,
                        scenes_root,
                        out_root,
                        run_id,
                        options,
                        work_dir,
                        fingerprint=fingerprint,
                        created_utc=created_utc,
                        parent_env=parent_env,
                        stops=stops,
                        fresh=True,
                    )
                if not path.exists():
                    raise BatchError(
                        f"dependency {dep.model} ran but wrote no artifact {dep.artifact!r}"
                    )
        found.setdefault(dep.model, {})[dep.artifact] = str(path)
    return found


def _run_dependency(
    manifest: Manifest,
    model: str,
    scenes_root: Path,
    out_root: Path,
    run_id: str,
    options: RunOptions,
    work_dir: Path,
    *,
    fingerprint: Fingerprint,
    created_utc: str,
    parent_env: Mapping[str, str],
    stops: Sequence[int],
    fresh: bool,
) -> None:
    declared = manifest.models[model].options
    dep_options = RunOptions(
        model=model,
        scene_ids=options.scene_ids,
        raw_root=options.raw_root,
        media_roots=options.media_roots,
        # Only what the dependency cannot run without (Griffin's ckpt_root). Every other option
        # was given for the model that was asked for, and the dependency keeps its defaults.
        options={
            key: value
            for key, value in options.options.items()
            if key in declared and declared[key].required
        },
        frame_timeout_s=options.frame_timeout_s,
        run_timeout_s=options.run_timeout_s,
        cache=options.cache and not fresh,
        work_dir=work_dir,
        force=options.force or fresh,
        # The same plugin, so the same interpreter.
        plugin_python=options.plugin_python,
    )
    report = run_batch(
        manifest,
        scenes_root,
        out_root,
        f"{run_id}-{model}",
        dep_options,
        created_utc=created_utc,
        parent_env=parent_env,
        fingerprint=fingerprint,
        stops=stops,
    )
    if stops:
        raise _Stop(_STOPPED)  # the model that was asked for gets its partial record too
    if report.status != "complete":
        raise BatchError(f"dependency {model} {report.status}: {report.reason}")


def _artifact_dir(work_dir: Path, spec: ModelSpec) -> Path | None:
    directory = work_dir / "artifacts" / spec.key
    return directory if directory.is_dir() else None


def _stored_provenance(
    out_root: Path, run_id: str, digest: str, *, force: bool
) -> Mapping[str, object] | None:
    """The provenance of an existing run directory; refuses another manifest without force."""
    if not (out_root / run_id / "run.json").is_file():
        return None
    meta = read_run_meta(out_root, run_id)
    provenance = meta.provenance
    if provenance is None:
        return None
    stored = provenance.get("manifest_sha256")
    if stored is not None and stored != digest and not force:
        raise ModelSpecError(
            f"run {run_id!r} was written with manifest_sha256 {stored}, the current manifest "
            f"is {digest}; use --force to mix them"
        )
    return provenance


def _stored_environment(provenance: Mapping[str, object] | None) -> dict[str, str]:
    if provenance is None:
        return {}
    raw = provenance.get("environment")
    if not isinstance(raw, Mapping):
        return {}
    out: dict[str, str] = {}
    for key, value in raw.items():  # pyright: ignore[reportUnknownVariableType]
        if isinstance(key, str) and isinstance(value, str):
            out[key] = value
    return out


def _recorded_checkpoint(provenance: Mapping[str, object] | None) -> CheckpointInfo | None:
    """The stored checkpoint record as it is, not checked against the file."""
    record = as_record(None if provenance is None else provenance.get("checkpoint"))
    path, size, mtime_ns, md5 = (record.get(key) for key in ("path", "size", "mtime_ns", "md5"))
    if not isinstance(path, str) or not isinstance(md5, str):
        return None
    if not isinstance(size, int) or not isinstance(mtime_ns, int):
        return None
    return CheckpointInfo(path, size, mtime_ns, md5)


def _verified_environment(
    provenance: Mapping[str, object] | None,
) -> tuple[CheckpointInfo | None, Mapping[str, str]]:
    """The previous run's environment with ``checkpoint_md5`` recomputed from the file on
    disk; empty (so the child is started) when there is no usable checkpoint record."""
    environment = _stored_environment(provenance)
    previous = provenance.get("checkpoint") if provenance is not None else None
    if not isinstance(previous, Mapping):
        return None, {}
    record = cast(Mapping[str, object], previous)
    path = record.get("path")
    if not isinstance(path, str) or not path:
        return None, {}
    try:
        info = checkpoint_info(Path(path), record)
    except CacheError:
        return None, {}
    environment["checkpoint_md5"] = info.md5
    environment["checkpoint_path"] = info.path
    return info, environment


def _restored_noise(
    provenance: Mapping[str, object] | None,
    checkpoint: CheckpointInfo | None,
    perturbation: PerturbationSpec | None,
) -> dict[str, object]:
    """``eval_noise``, ``trained_with_noise`` and ``loaded_model`` from the stored run,
    only while the checkpoint on disk still hashes to the digest that run recorded; never
    invented.

    ``eval_noise`` describes the frames of a run, so it is kept only when the stored run
    recorded the same fault spec as this one (both none, or equal objects): a clean run
    never inherits the report of a faulted one, nor the other way round.
    ``trained_with_noise`` and ``loaded_model`` belong to the checkpoint alone.
    """
    if provenance is None or checkpoint is None:
        return {}
    previous = provenance.get("checkpoint")
    if not isinstance(previous, Mapping):
        return {}
    if cast(Mapping[str, object], previous).get("md5") != checkpoint.md5:
        return {}
    out: dict[str, object] = {}
    eval_noise = provenance.get("eval_noise")
    recorded = None if perturbation is None else perturbation.to_json()
    if isinstance(eval_noise, str) and provenance.get("perturbation") == recorded:
        out["eval_noise"] = eval_noise
    loaded_model = provenance.get("loaded_model")
    if isinstance(loaded_model, str):
        out["loaded_model"] = loaded_model
    if "trained_with_noise" in provenance:
        trained = provenance["trained_with_noise"]
        if trained is None:
            out["trained_with_noise"] = None
        elif isinstance(trained, Mapping):
            values = cast(Mapping[object, object], trained)
            flat = {
                key: value
                for key, value in values.items()
                if isinstance(key, str) and isinstance(value, (bool, int, float, str))
            }
            if len(flat) == len(values):
                out["trained_with_noise"] = flat
    return out


def _kept_reports(
    stored: Mapping[str, object] | None, perturbation: PerturbationSpec | None
) -> tuple[dict[str, object], dict[str, object]]:
    """What the plugin reported (the keys of ``_restored_noise``, and ``code_commit``) for a run
    that only skips scenes: it describes the boxes beside it, as the ``checkpoint`` record does.

    A checkpoint file that is gone takes nothing back: a job reads a copy in its scratch folder.
    When the file is there with other content, ``_restored_noise`` leaves its keys out."""
    recorded = _recorded_checkpoint(stored)
    noise: dict[str, object] = {}
    if recorded is not None:
        try:
            now = checkpoint_info(Path(recorded.path), recorded.as_json())
        except (CacheError, OSError):
            now = recorded
        noise = _restored_noise(stored, now, perturbation)
    # The options were found equal (_check_stored_settings), but for the path of a checkpoint.
    options = as_record(None if stored is None else stored.get("options"))
    return noise, _restored_code_commit(stored, options)


def _check_hello_checkpoint(
    child: PluginProcess, previous: CheckpointInfo | None, *, expected: str | None = None
) -> CheckpointInfo | None:
    """Hash the file the child names, and refuse a wrong file or digest.

    When the manifest declares ``checkpoint: {option: NAME}`` the child *must* report the
    absolute path it hashed (``expected``); a hello without it would bypass digest
    verification and the cache key, so it is a protocol violation. Models without the key
    may omit it.
    """
    path = child.hello.environment.get("checkpoint_path")
    if expected is not None and not path:
        child.close(grace_s=1.0)
        raise RunnerError(
            "protocol violation: hello.environment.checkpoint_path is required because the "
            "model declares checkpoint: {option: NAME}"
        )
    if not path:
        return None
    if expected is not None and Path(path).expanduser().resolve() != Path(expected).resolve():
        child.close(grace_s=1.0)
        raise RunnerError(
            f"protocol violation: hello names checkpoint {path!r} but --option names {expected!r}"
        )
    try:
        info = checkpoint_info(Path(path), previous.as_json() if previous else None)
    except CacheError as exc:
        child.close(grace_s=1.0)
        raise RunnerError(f"protocol violation: {exc}") from None
    reported = child.hello.environment.get("checkpoint_md5")
    if info.md5 != reported:
        child.close(grace_s=1.0)
        raise RunnerError(
            f"protocol violation: hello reports checkpoint_md5 {reported} but {path} hashes "
            f"to {info.md5}"
        )
    return info


def _rows_of(scene: Scene, results: Sequence[TimedResult]) -> list[PredictionBox]:
    rows: list[PredictionBox] = []
    for time_us, result in results:
        for box in result.boxes:
            rows.append(to_prediction_box(box, scene_id=scene.scene_id, time_us=time_us))
    return rows


def _run_scene(
    child: PluginProcess,
    scene: Scene,
    scene_dir: Path,
    spec: ModelSpec,
    *,
    agent_ids: Sequence[str],
    source: str,
    effective: Mapping[str, object],
    work_dir: Path,
    options: RunOptions,
    frame_timeout: float,
    deadline: float | None,
    device: str,
    first_id: int,
    artifacts: Mapping[str, Mapping[str, str]],
    out: _SceneRun,
    capture: FeatureStore | None = None,
    fault_ego_id: str | None = None,
    repair: ActiveRepair | None = None,
    stops: Sequence[int] = (),
) -> None:
    by_id = {agent.agent_id: agent for agent in scene.agents}
    requested = set(agent_ids)
    samples = pose_times(scene)
    perturbation = options.perturbation
    # The child is told about the faults only when its manifest declares frame inputs, so
    # a child that rejects keys it does not know never sees a new one.
    run_faults: RunFaults | None = None
    if perturbation is not None and fault_ego_id is not None and spec.inputs.frame_inputs:
        run_faults = RunFaults(format_version=perturbation.version, ego_agent_id=fault_ego_id)
    configure = Configure(
        model=spec.key,
        scene_id=scene.scene_id,
        agents=tuple(AgentRef(a, by_id[a].agent_type.value) for a in agent_ids),
        source=source,
        options=dict(effective),
        work_dir=str(work_dir),
        scene_dir=str(scene_dir.resolve()),
        raw_root=str(options.raw_root.resolve()) if options.raw_root else None,
        artifacts={model: dict(names) for model, names in artifacts.items()},
        device=device,
        sensors=tuple(sensor_json(s) for s in scene.sensors if s.agent_id in requested),
        samples=tuple(samples),
        capture=capture.request() if capture is not None else None,
        faults=run_faults,
    )
    if capture is not None:
        capture.begin_scene(scene.scene_id)
    child.send(configure)
    answer = _receive(child, frame_timeout, deadline, stops)
    while isinstance(answer, Progress):  # a model may report its start-up before configured
        answer = _receive(child, frame_timeout, deadline, stops)
    if isinstance(answer, Error):
        raise _SceneFailed(f"{answer.code}: {answer.message}")
    if not isinstance(answer, Configured):
        raise _Stop(f"plugin_error: expected configured, got {type(answer).__name__}")
    out.timings = dict(answer.timings)
    if answer.eval_noise is not None:
        out.noise["eval_noise"] = answer.eval_noise
    if answer.trained_with_noise_reported or answer.trained_with_noise is not None:
        noise = answer.trained_with_noise
        out.noise["trained_with_noise"] = dict(noise) if noise is not None else None
    if answer.loaded_model is not None:
        out.noise["loaded_model"] = answer.loaded_model
    if capture is not None:
        capture.child_state(answer.capture, configured=True)
    frame_id = first_id
    for time_us in samples:
        recorded = 0 if repair is None else len(repair.frames)
        try:
            frame, files = build_frame(
                scene,
                scene_dir,
                spec,
                frame_id=frame_id,
                time_us=time_us,
                agent_ids=agent_ids,
                work_dir=work_dir,
                media_roots=options.media_roots,
                raw_root=options.raw_root,
                perturbation=perturbation,
                ego_agent_id=fault_ego_id or (agent_ids[0] if agent_ids else None),
                report_faults=run_faults is not None,
                repair=repair,
            )
        except RepairError as exc:
            remove_inputs(work_dir, frame_id)
            raise _Stop(f"repair_error: {exc}") from None
        if not any(agent in frame.poses for agent in requested):
            remove_inputs(work_dir, frame_id)
            if repair is not None:
                del repair.frames[recorded:]  # never sent, so not in repair.json
            continue
        if deadline is not None and time.monotonic() >= deadline:
            remove_inputs(work_dir, frame_id)
            raise _Stop(f"timeout: run_timeout_s reached before frame {frame_id}")
        child.send(frame)
        out.frames += 1
        try:
            result = _await_result(child, frame_id, frame_timeout, deadline, stops)
        except RunnerTimeout:
            child.cancel(frame_id)
            try:
                _receive(child, spec.resources.grace_s, None, stops)
            except RunnerError:
                pass
            raise _SceneFailed(
                f"timeout: frame {frame_id} at {time_us} µs exceeded {frame_timeout:g} s"
            ) from None
        finally:
            remove_inputs(work_dir, frame_id)
        if isinstance(result, Error):
            raise _SceneFailed(f"{result.code}: {result.message}")
        for box in result.boxes:
            if box.agent_id not in requested:
                raise _Stop(
                    f"plugin_error: box for agent {box.agent_id!r}, which frame {frame_id} "
                    "did not request"
                )
            out.rows.append(to_prediction_box(box, scene_id=scene.scene_id, time_us=time_us))
        if capture is not None:
            capture.child_state(result.capture, configured=False)
            capture.accept(time_us, result.artifacts)
            # The result cache keeps boxes only: feature files live in the run folder.
            kept = tuple(name for name in result.artifacts if not is_feature_name(name))
            result = replace(result, artifacts=kept, capture=None)
        out.results.append((time_us, result))
        for file in files:
            out.inputs[file.relative] = file
        frame_id += 1


def _receive(
    child: PluginProcess, timeout: float, deadline: float | None, stops: Sequence[int]
) -> Message:
    if deadline is not None:
        timeout = max(0.01, min(timeout, deadline - time.monotonic()))
    try:
        return child.receive(timeout, stops)
    except RunnerStopped:
        raise _Stop(_STOPPED) from None
    except RunnerTimeout:
        if deadline is not None and time.monotonic() >= deadline:
            raise _Stop("timeout: run_timeout_s reached") from None
        raise


def _await_result(
    child: PluginProcess,
    frame_id: int,
    timeout: float,
    deadline: float | None,
    stops: Sequence[int],
) -> Result | Error:
    """The result or error for ``frame_id``; progress lines are skipped."""
    end = time.monotonic() + timeout
    while True:
        message = _receive(child, max(0.01, end - time.monotonic()), deadline, stops)
        if isinstance(message, Progress):
            continue
        if isinstance(message, Error) and message.id is None:
            raise _Stop(f"plugin_error: {message.code}: {message.message}")
        if isinstance(message, (Result, Error)):
            if message.id != frame_id:
                raise _Stop(f"plugin_error: answer for frame {message.id}, expected {frame_id}")
            return message
        raise _Stop(
            f"plugin_error: unexpected {type(message).__name__} while waiting for frame {frame_id}"
        )


__all__ = [
    "EXIT_EVAL",
    "EXIT_OK",
    "EXIT_PROTOCOL",
    "EXIT_TIMEOUT",
    "EXIT_USER",
    "BatchError",
    "BatchReport",
    "RunOptions",
    "SceneCacheLike",
    "SceneOutcome",
    "TimedResult",
    "asked_outputs",
    "check_agent_list",
    "check_job_run",
    "check_stored_scenes",
    "provenance_json",
    "require_checkpoint",
    "resolve_checkpoint_option",
    "run_batch",
    "run_meta_for",
    "select_agents",
    "utc_now",
]
