# SPDX-License-Identifier: Apache-2.0
# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportArgumentType=false, reportAttributeAccessIssue=false, reportOptionalMemberAccess=false, reportIndexIssue=false, reportUnknownLambdaType=false
"""Read-only detection and indexing of raw datasets on a cluster.

This is the login-node half of cluster datasets: it recognises a built-in raw
layout, reads the adapter's scene index, and computes a bounded metadata
fingerprint. It never converts, writes, or reads scene data such as images or
point clouds. The schemas are frozen in ``docs/datasets/cluster-datasets.md``.
"""

from __future__ import annotations

import fcntl
import getpass
import hashlib
import json
import os
import shutil
import socket
import subprocess
import time
from collections.abc import Callable, Mapping
from concurrent.futures import ProcessPoolExecutor, as_completed
from contextlib import contextmanager
from pathlib import Path
from typing import Any, cast

from coperceive.adapters.build import BuildError, ManifestAdapter
from coperceive.adapters.ingest import ingest, manifest_changed, manifest_sha256
from coperceive.adapters.prefetch import collecting
from coperceive.adapters.readers.numpy_yaml import yaml_loader_kind
from coperceive.adapters.registry import RegistryError, resolve_adapter
from coperceive.adapters.scene_paths import safe_scene_id, scene_path
from coperceive.adapters.spec import SpecError
from coperceive.errors import CoperceiveError
from coperceive.remote.recognise import (
    DETECT_PROBE_SCENES,
    GRIFFIN_SUBSETS,
    SPLITS,
    is_dair_v2x_c,
    is_v2v4real,
    is_v2xset,
    scene_dirs,
)

DETECT_SCHEMA = "coperceive-cluster-detect-1"
INDEX_SCHEMA = "coperceive-cluster-index-1"
CACHE_SCHEMA = "coperceive-cluster-dataset-cache-1"
SCENE_STATUS_SCHEMA = "coperceive-cluster-scene-status-1"
PREPARE_PROGRESS_SCHEMA = "coperceive-cluster-prepare-progress-1"
CACHE_DIR = "coperceive-cache"
DEFAULT_MAX_ENTRIES = 200_000
DEFAULT_MAX_SCENES = 5_000
DEFAULT_TIMEOUT_S = 30.0
# Index progress (``dataset index --progress-json``): at most one ``checking`` event per
# this many seconds of the fingerprint walk.
CHECKING_EVERY_S = 2.0
_BUILTIN = ("griffin", "opv2v", "v2xset", "v2v4real", "dair-v2x-c")
# Shared with the folder scan's "Recognised as" (coperceive/remote/recognise.py).
_SPLITS = SPLITS
_GRIFFIN_SUBSETS = GRIFFIN_SUBSETS


class DatasetError(RuntimeError):
    """The path is not a dataset, or the request cannot be bounded safely."""


def _real(path: str | Path) -> Path:
    return Path(os.path.realpath(path))


def _licence(adapter: object) -> dict[str, object] | None:
    spec = getattr(adapter, "spec", None)
    licence = getattr(spec, "licence", None) or getattr(adapter, "licence", None)
    if licence is None:
        return None
    return {
        "status": licence.status,
        "spdx": licence.spdx,
        "notice": licence.notice,
        "links": list(licence.links),
    }


def _params_for(adapter: str, path: Path, split: str | None = None) -> dict[str, str]:
    if adapter == "dair-v2x-c":
        if split not in ("train", "val"):
            raise DatasetError(
                "cannot tell whether this DAIR-V2X-C copy has train or val annotations"
            )
        return {"split": split}
    if adapter in _SPLITS:
        chosen = split or _split_for(adapter, path)
        if chosen is None:
            raise DatasetError("cannot tell which split this directory belongs to")
        return {"split": chosen}
    if adapter == "griffin":
        for part in path.parts:
            if part in _GRIFFIN_SUBSETS:
                return {"subset": part}
        return {"subset": _GRIFFIN_SUBSETS[0]}
    return {}


def _split_for(adapter: str, path: Path) -> str | None:
    allowed = _SPLITS[adapter]
    if path.name in allowed and path.is_dir():
        return path.name
    present = [name for name in allowed if (path / name).is_dir()]
    return present[0] if present else None


def _raw_and_split(
    adapter: str, raw_root: Path, split: str | None = None
) -> tuple[Path, str | None]:
    """The dataset root and the one split to work on. Never guesses between splits."""
    if adapter not in _SPLITS:
        if split:
            raise DatasetError(f"{adapter} has no splits; leave the split out")
        return raw_root, None
    allowed = _SPLITS[adapter]
    if split is not None and split not in allowed:
        raise DatasetError(
            f"{split!r} is not a {adapter} split; choose one of: {', '.join(allowed)}"
        )
    if raw_root.name in allowed and raw_root.is_dir():
        if split is not None and split != raw_root.name:
            raise DatasetError(f"{raw_root} is the {raw_root.name} split, not {split}")
        return raw_root.parent, raw_root.name
    present = [name for name in allowed if (raw_root / name).is_dir()]
    if not present:
        raise DatasetError(f"no split directory ({', '.join(allowed)}) under {raw_root}")
    if split is not None:
        if split not in present:
            raise DatasetError(f"no {split} split under {raw_root}; it has: {', '.join(present)}")
        return raw_root, split
    if len(present) > 1:
        raise DatasetError(f"{raw_root} holds several splits ({', '.join(present)}); choose one")
    return raw_root, present[0]


# Detection looks at this many scenes' agent folders at most; it never lists frames.
_DETECT_PROBE_SCENES = DETECT_PROBE_SCENES


_scene_dirs = scene_dirs
_is_v2xset = is_v2xset


def _fingerprint(
    root: Path,
    *,
    max_entries: int = DEFAULT_MAX_ENTRIES,
    deadline: float,
    sizes: dict[str, int] | None = None,
    checking: Callable[[int], None] | None = None,
) -> dict[str, object]:
    """Bounded sha1 over file and directory metadata below ``root``.

    With ``sizes``, file bytes are also summed per top-level entry (a scene
    directory below a split), so the index needs no second walk. ``checking``
    is called with the entries read so far, at the start and then at most every
    ``CHECKING_EVERY_S`` seconds.
    """
    lines: list[str] = []
    prefix = len(str(root)) + 1
    entries = 0
    truncated = False
    pending = [root]
    next_check = float("-inf")
    while pending:
        now = time.monotonic()
        if now >= deadline:
            truncated = True
            break
        if checking is not None and now >= next_check:
            checking(entries)
            next_check = now + CHECKING_EVERY_S
        folder = pending.pop()
        try:
            with os.scandir(folder) as iterator:
                for entry in iterator:
                    if entries >= max_entries or time.monotonic() >= deadline:
                        truncated = True
                        break
                    entries += 1
                    try:
                        stat = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    relative = entry.path[prefix:]
                    kind = "d" if entry.is_dir(follow_symlinks=False) else "f"
                    lines.append(f"{kind}\t{relative}\t{stat.st_size}\t{stat.st_mtime_ns}")
                    if sizes is not None and kind == "f":
                        top = relative.split(os.sep, 1)[0]
                        sizes[top] = sizes.get(top, 0) + stat.st_size
                    if kind == "d":
                        pending.append(Path(entry.path))
                else:
                    continue
                break
        except OSError:
            continue
    lines.sort()
    digest = hashlib.sha1("\n".join(lines).encode("utf-8")).hexdigest()
    return {
        "algorithm": "sha1-mtime-size-v1",
        "digest": digest,
        "entries": entries,
        "truncated": truncated,
    }


def _scene_error(scene_id: str, exc: BaseException) -> str:
    """``scene: reason`` on one line, as the index ``errors`` list holds them."""
    text = " ".join(str(exc).split()) or type(exc).__name__
    return text if text.startswith(f"{scene_id}:") else f"{scene_id}: {text}"


def cache_relative_path(adapter: str, raw_root: str | Path, split: str | None) -> str:
    real = _real(raw_root)
    root_hash = hashlib.sha1(str(real).encode("utf-8")).hexdigest()[:12]
    pieces = [CACHE_DIR, adapter, root_hash, split or "all"]
    return "/".join(pieces)


def _inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _directory_bytes(root: Path, *, max_entries: int, deadline: float | None = None) -> int:
    total = 0
    seen = 0
    pending = [root]
    while pending and seen < max_entries:
        if deadline is not None and time.monotonic() >= deadline:
            break
        folder = pending.pop()
        try:
            with os.scandir(folder) as iterator:
                for entry in iterator:
                    if seen >= max_entries:
                        break
                    seen += 1
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            pending.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def cache_split_dir(
    results_root: str | Path, adapter: str, raw_root: str | Path, split: str | None
) -> Path:
    return Path(results_root) / cache_relative_path(adapter, raw_root, split)


def _dataset_json_path(cache_dir: Path) -> Path:
    return cache_dir / "dataset.json"


def _read_dataset(cache_dir: Path) -> dict[str, Any]:
    path = _dataset_json_path(cache_dir)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DatasetError(f"cannot read {path}: {exc}") from None
    if payload.get("schema") != CACHE_SCHEMA:
        raise DatasetError(f"{path} is not a {CACHE_SCHEMA} document")
    return cast(dict[str, Any], payload)


def _write_dataset(cache_dir: Path, payload: dict[str, Any]) -> None:
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = _dataset_json_path(cache_dir)
    # Array tasks on several nodes write here: a pid alone is not unique.
    temporary = cache_dir / f".dataset.json.{socket.gethostname()}.{os.getpid()}.tmp"
    temporary.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


# The reason a ready scene turns stale when its adapter's conversion rules changed.
MANIFEST_CHANGED = "adapter manifest changed"
RAW_CHANGED = "raw dataset fingerprint changed"
# Why the status cannot say whether the raw files changed: a walk hit its bound.
RAW_CHECK_INCOMPLETE = "raw check incomplete"


def _complete(fingerprint: object) -> bool:
    return isinstance(fingerprint, dict) and not fingerprint.get("truncated", False)


def _raw_changed(stored: object, current: Mapping[str, object]) -> bool:
    """Whether two raw walks prove the raw files changed.

    Only two complete walks can: a walk cut off by its entry or time bound
    covers a different part of the tree each run, so its digest changes with
    no raw change at all. A truncated walk therefore never marks a scene stale.
    """
    if not _complete(stored) or not _complete(current):
        return False
    assert isinstance(stored, dict)
    return stored.get("digest") != current.get("digest")


def _mark_raw_stale(dataset: dict[str, Any]) -> None:
    for record in dataset.get("scenes", {}).values():
        if record.get("state") == "ready":
            record["state"] = "stale"
            record["reason"] = RAW_CHANGED


def _adapter_digest(adapter_name: object) -> str | None:
    """The current manifest digest of ``adapter_name``; ``None`` when it has none or is unknown."""
    if not isinstance(adapter_name, str):
        return None
    try:
        return manifest_sha256(resolve_adapter(adapter_name))
    except (RegistryError, SpecError, OSError):
        return None


def _mark_manifest_stale(cache: Path, dataset: dict[str, Any]) -> None:
    """Every ready scene prepared under another adapter manifest becomes stale."""
    current = _adapter_digest(dataset.get("adapter"))
    if current is None:
        return
    for scene_id, record in dataset.get("scenes", {}).items():
        if record.get("state") != "ready":
            continue
        folder = scene_path(cache, safe_scene_id(scene_id))
        if manifest_changed(folder, current):
            record["state"] = "stale"
            record["reason"] = MANIFEST_CHANGED


def _scene_ready(cache_dir: Path, scene_id: str) -> bool:
    safe_scene_id(scene_id)
    folder = scene_path(cache_dir, scene_id)
    return (folder / "manifest.json").is_file() and (folder / "COMPLETE.json").is_file()


def _status_record(cache_dir: Path, record: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "scene_id": record.get("scene_id"),
        "state": record.get("state"),
        "reason": record.get("reason"),
        "job_id": record.get("job_id"),
        "prepared_unix": record.get("prepared_unix"),
        "scene_dir": record.get("scene_dir"),
        "images": record.get("images"),
    }


def prepare_progress(
    stage: str,
    *,
    scene_id: str | None,
    done: int,
    total: int,
    message: str,
    state: str | None = None,
) -> dict[str, Any]:
    return {
        "schema": PREPARE_PROGRESS_SCHEMA,
        "stage": stage,
        "scene_id": scene_id,
        "state": state,
        "done": done,
        "total": total,
        "message": message,
    }


_LOCK_STALE_S = 120.0
_LOCK_WAIT_S = 600.0


@contextmanager
def _cache_lock(cache: Path):
    """Exclusive access to ``dataset.json``, across processes and nodes.

    ``flock`` serialises processes on one node; prepare array tasks run on
    several nodes, where ``flock`` may be node-local (Lustre's ``localflock``),
    so an atomic ``mkdir`` guards the read-modify-write as well. The section is
    a JSON read and write; a lock directory older than two minutes was left by
    a task that died and is taken over.
    """
    cache.mkdir(parents=True, exist_ok=True)
    lock_path = cache / ".dataset.json.lock"
    with open(lock_path, "a+", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            with _directory_lock(cache / ".dataset.json.lockdir"):
                yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@contextmanager
def _directory_lock(path: Path):
    deadline = time.monotonic() + _LOCK_WAIT_S
    while True:
        try:
            path.mkdir()
            break
        except FileExistsError:
            try:
                if time.time() - path.stat().st_mtime > _LOCK_STALE_S:
                    path.rmdir()
                    continue
            except OSError:
                pass
            if time.monotonic() > deadline:
                raise DatasetError(f"timed out waiting for {path.name}") from None
            time.sleep(0.05)
    try:
        yield
    finally:
        try:
            path.rmdir()
        except OSError:
            pass


def _job_alive(job_id: str) -> bool | None:
    """True/False from squeue, or None when squeue is unavailable."""
    try:
        result = subprocess.run(
            ["squeue", "-h", "-j", job_id, "-o", "%T"],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.returncode == 0 and bool(result.stdout.strip())


# A claim at least this old is taken over by the next prepare, live job or not.
CLAIM_TAKEOVER_S = 4 * 3600


def _queued_jobs() -> set[str] | None:
    """This user's queued and running job ids from one ``squeue``; ``None`` without squeue.

    ``-r`` prints one line per array task, as ``<array>_<task>``: the form a
    prepare claim records (``_slurm_job_id``).
    """
    try:
        user = getpass.getuser()
        result = subprocess.run(
            ["squeue", "-h", "-r", "-u", user, "-o", "%i"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    return {line.strip() for line in result.stdout.splitlines() if line.strip()}


def live_claims(dataset: Mapping[str, Any], *, now: float, queued: set[str] | None) -> list[str]:
    """The preparing scenes whose claim a queued or running job still holds.

    The same rules as ``_claim_still_live``, with one ``squeue`` for the whole
    split instead of one per scene. A claim with no time is live; one older
    than ``CLAIM_TAKEOVER_S`` is not. Without squeue (``queued`` is ``None``)
    every younger claim counts as live. A claim held by another user's job is
    not in this user's queue, so it reads as dead here. A prepare task still
    checks that claim itself and skips the scene while the job runs.
    """
    live: list[str] = []
    for scene_id, record in sorted(dataset.get("scenes", {}).items()):
        if record.get("state") != "preparing":
            continue
        claimed = record.get("claimed_unix")
        if not isinstance(claimed, (int, float)):
            live.append(scene_id)
            continue
        if now - float(claimed) >= CLAIM_TAKEOVER_S:
            continue
        owner = record.get("job_id")
        if queued is None or not isinstance(owner, str) or not owner or owner in queued:
            live.append(scene_id)
    return live


def _claim_still_live(record: Mapping[str, Any], current_job: str | None, now: float) -> bool:
    if record.get("state") != "preparing":
        return False
    owner = record.get("job_id")
    if current_job and owner == current_job:
        return True
    claimed = record.get("claimed_unix")
    if not isinstance(claimed, (int, float)):
        return True
    if now - float(claimed) >= CLAIM_TAKEOVER_S:
        return False
    if isinstance(owner, str) and owner:
        alive = _job_alive(owner)
        if alive is False:
            return False
    return True


def _slurm_job_id() -> str | None:
    """This task's job id; ``<array>_<task>`` in a prepare array (squeue takes both)."""
    array = os.environ.get("SLURM_ARRAY_JOB_ID", "").strip()
    task = os.environ.get("SLURM_ARRAY_TASK_ID", "").strip()
    if array.isdigit() and task.isdigit():
        return f"{array}_{task}"
    return os.environ.get("SLURM_JOB_ID", "").strip() or None


def mark_scene_images(cache: Path, scene_id: str, mode: str) -> None:
    """Record which camera-image mode a prepared scene uses."""
    safe_scene_id(scene_id)
    with _cache_lock(cache):
        try:
            dataset = _read_dataset(cache)
        except DatasetError:
            return
        record = dataset.get("scenes", {}).get(scene_id)
        if isinstance(record, dict):
            record["images"] = mode
            dataset["updated_unix"] = int(time.time())
            _write_dataset(cache, dataset)


def _claim_and_prepare_scene(
    adapter_name: str,
    raw_root: str,
    cache_root: str,
    scene_id: str,
    params: Mapping[str, str],
    job_id: str | None,
    images: str = "originals",
) -> tuple[str, str, str | None, int | None]:
    from coperceive.camera_images import stage_images  # pyarrow, PIL: preparing only

    scene_id = safe_scene_id(scene_id)
    raw = Path(raw_root)
    cache = Path(cache_root)
    adapter = resolve_adapter(adapter_name)
    now = time.time()
    restage = False
    with _cache_lock(cache):
        dataset = _read_dataset(cache)
        record = dataset.setdefault("scenes", {}).setdefault(
            scene_id,
            {
                "state": "not_prepared",
                "reason": None,
                "job_id": None,
                "prepared_unix": None,
                "scene_dir": scene_id,
            },
        )
        if (
            record.get("state") == "ready"
            and _scene_ready(cache, scene_id)
            and not manifest_changed(scene_path(cache, scene_id), manifest_sha256(adapter))
        ):
            if record.get("images") == images:
                return scene_id, "ready", None, record.get("prepared_unix")
            # Ready in the other camera-image mode (or from before modes): only its
            # image paths and previews change, the scene is not ingested again.
            restage = True
        if not restage and _claim_still_live(record, job_id, now):
            return scene_id, "preparing", "another prepare job claimed this scene", None
        record.update(
            {
                "state": "preparing",
                "reason": None,
                "job_id": job_id,
                "claimed_unix": int(now),
                "prepared_unix": None,
            }
        )
        dataset["updated_unix"] = int(now)
        _write_dataset(cache, dataset)
    if restage:
        started = time.perf_counter()
        try:
            stage_images(scene_path(cache, scene_id), raw, images)
            state, reason, prepared = "ready", None, int(time.time())
        except Exception as exc:  # noqa: BLE001 - reported per scene
            state, reason, prepared = "failed", f"{type(exc).__name__}: {exc}", None
        _log_timing(
            cache,
            {"scene_id": scene_id, "job_id": job_id, "images": images, "restage": True,
             "previews_s": round(time.perf_counter() - started, 2), "state": state},
        )  # fmt: skip
        return _finish_scene(cache, scene_id, job_id, state, reason, prepared, images)
    partial_root = cache / ".partial"
    partial_root.mkdir(parents=True, exist_ok=True)
    temporary = scene_path(partial_root, scene_id)
    if temporary.is_symlink():
        raise DatasetError("unsafe scene path: symlink")
    shutil.rmtree(temporary, ignore_errors=True)
    state = "failed"
    reason: str | None = None
    prepared: int | None = None
    started, cpu_started = time.perf_counter(), time.process_time()
    previews_s = 0.0
    with collecting() as stats:
        try:
            ingest(
                adapter,
                raw,
                partial_root,
                params=params,
                workers=1,
                scene_ids=[scene_id],
            )
            produced = scene_path(partial_root, scene_id)
            if (
                not (produced / "manifest.json").is_file()
                or not (produced / "COMPLETE.json").is_file()
            ):
                raise DatasetError("ingest finished without a complete scene")
            staged = time.perf_counter()
            stage_images(produced, raw, images)
            previews_s = time.perf_counter() - staged
            destination = scene_path(cache, scene_id)
            old = scene_path(cache, f".old-{scene_id}")
            if old.is_symlink():
                raise DatasetError("unsafe scene path: symlink")
            if old.exists():
                shutil.rmtree(old)
            if destination.exists():
                destination.rename(old)
            os.replace(produced, destination)
            if old.exists():
                shutil.rmtree(old)
            state = "ready"
            prepared = int(time.time())
        except Exception as exc:  # noqa: BLE001 - one bad scene must not abort the dataset
            state = "failed"
            reason = f"{type(exc).__name__}: {exc}"
        finally:
            shutil.rmtree(temporary, ignore_errors=True)
            try:
                partial_root.rmdir()
            except OSError:
                pass
    _log_timing(
        cache,
        {
            "scene_id": scene_id,
            "job_id": job_id,
            "images": images,
            "state": state,
            "io_threads": stats.threads,
            "files_read": stats.files,
            "mb_read": round(stats.bytes / 1024**2, 1),
            "read_wait_s": round(stats.wait_s, 2),
            "build_s": round(stats.build_s, 2),
            "write_s": round(stats.write_s, 2),
            "previews_s": round(previews_s, 2),
            "total_s": round(time.perf_counter() - started, 2),
            "cpu_s": round(time.process_time() - cpu_started, 2),
            "yaml_loader": yaml_loader_kind(),
        },
    )
    return _finish_scene(cache, scene_id, job_id, state, reason, prepared, images)


TIMING_LOG = ".timing.jsonl"


def _log_timing(cache: Path, record: dict[str, Any]) -> None:
    """One line per prepared scene: in the job log, and in the cache for the next preview.

    ``read_wait_s`` is how long parsing waited for raw files still being read;
    ``build_s`` includes it. The app estimates the next prepare from these lines.
    """
    line = json.dumps({"unix": int(time.time()), "host": socket.gethostname(), **record})
    print(f"coperceive-timing {line}", flush=True)
    try:
        with open(cache / TIMING_LOG, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError:
        pass


def _finish_scene(
    cache: Path,
    scene_id: str,
    job_id: str | None,
    state: str,
    reason: str | None,
    prepared: int | None,
    images: str,
) -> tuple[str, str, str | None, int | None]:
    with _cache_lock(cache):
        dataset = _read_dataset(cache)
        record = dataset.setdefault("scenes", {}).setdefault(scene_id, {})
        if record.get("job_id") != job_id:
            # A newer owner took this scene over while we were finishing; never
            # overwrite its state with our (superseded) result.
            return (
                scene_id,
                str(record.get("state") or "preparing"),
                "superseded by another prepare job",
                None,
            )
        record.update(
            {
                "state": state,
                "reason": reason,
                "job_id": job_id,
                "prepared_unix": prepared,
                "scene_dir": scene_id,
            }
        )
        if state == "ready":
            record["images"] = images
        dataset["updated_unix"] = int(time.time())
        _write_dataset(cache, dataset)
    return scene_id, state, reason, prepared


def prepare_cluster_dataset(
    adapter_name: str,
    raw_root: str | Path,
    cache_dir: str | Path,
    *,
    scenes: list[str] | None = None,
    workers: int = 1,
    progress: Callable[[dict[str, Any]], None] | None = None,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    split: str | None = None,
    images: str = "originals",
) -> dict[str, Any]:
    """Prepare selected scenes in parallel, with per-scene atomic staging.

    ``images`` is the camera-image mode, ``originals`` or ``previews``
    (docs/datasets/cluster-datasets.md, "Camera images").
    """
    from coperceive.camera_images import IMAGE_MODES  # pyarrow, PIL: preparing only

    if adapter_name not in _BUILTIN:
        raise DatasetError(f"{adapter_name!r} is not a built-in cluster adapter")
    if images not in IMAGE_MODES:
        raise DatasetError(f"camera images must be one of {', '.join(IMAGE_MODES)}, not {images!r}")
    raw = _real(raw_root)
    cache = _real(cache_dir)
    if not raw.is_dir():
        raise DatasetError(f"raw root is not a directory: {raw}")
    raw, split = _raw_and_split(adapter_name, raw, split)
    if _inside(cache, raw):
        raise DatasetError("the cache directory must not be inside the raw dataset root")
    params = _params_for(adapter_name, raw, split)
    adapter = cast(ManifestAdapter, resolve_adapter(adapter_name))
    unlisted: list[str] = []
    refs = list(adapter.scenes(raw, params, errors=unlisted))
    wanted = set(scenes) if scenes else None
    selected = [ref for ref in refs if wanted is None or ref.scene_id in wanted]
    if wanted is not None:
        missing = wanted - {ref.scene_id for ref in refs}
        reasons = [line for line in unlisted if line.split(":", 1)[0] in missing]
        if reasons:
            raise DatasetError(f"cannot read scene {reasons[0]}")
        if missing:
            raise DatasetError(f"unknown scene(s): {', '.join(sorted(missing))}")
    if not selected:
        raise DatasetError("no scenes selected")
    fingerprint = _fingerprint(
        raw / split if split else raw,
        max_entries=DEFAULT_MAX_ENTRIES,
        deadline=time.monotonic() + max(2.0, timeout_s),
    )
    notify = progress or (lambda _event: None)
    with _cache_lock(cache):
        try:
            dataset = _read_dataset(cache)
        except DatasetError:
            dataset = {
                "schema": CACHE_SCHEMA,
                "adapter": adapter_name,
                "raw_root": str(raw),
                "split": split,
                "params": params,
                "cache_root": str(cache),
                "raw_fingerprint": fingerprint,
                "created_unix": int(time.time()),
                "updated_unix": int(time.time()),
                "scenes": {},
            }
        stored = dataset.get("raw_fingerprint")
        if _raw_changed(stored, fingerprint):
            _mark_raw_stale(dataset)
        _mark_manifest_stale(cache, dataset)
        for ref in refs:
            dataset.setdefault("scenes", {}).setdefault(
                ref.scene_id,
                {
                    "state": "not_prepared",
                    "reason": None,
                    "job_id": None,
                    "prepared_unix": None,
                    "scene_dir": ref.scene_id,
                },
            )
        # Keep a complete fingerprint over a truncated one, so a later complete
        # walk can still compare against it.
        if _complete(fingerprint) or not _complete(stored):
            dataset["raw_fingerprint"] = fingerprint
        dataset["updated_unix"] = int(time.time())
        _write_dataset(cache, dataset)
    job_id = _slurm_job_id()
    total = len(selected)
    done = 0
    pool_size = max(1, min(workers, total))
    results: dict[str, tuple[str, str | None]] = {}
    with ProcessPoolExecutor(max_workers=pool_size) as pool:
        futures = {
            pool.submit(
                _claim_and_prepare_scene,
                adapter_name,
                str(raw),
                str(cache),
                ref.scene_id,
                params,
                job_id,
                images,
            ): ref.scene_id
            for ref in selected
        }
        for future in as_completed(futures):
            scene_id, state, reason, _prepared = future.result()
            results[scene_id] = (state, reason)
            done += 1
            notify(
                prepare_progress(
                    "scene",
                    scene_id=scene_id,
                    done=done,
                    total=total,
                    message=state,
                    state=state,
                )
            )
    notify(
        prepare_progress(
            "done", scene_id=None, done=done, total=total, message="finished", state=None
        )
    )
    return dataset_status_document(cache)


def dataset_status_document(
    cache_dir: str | Path, *, refresh_stale: bool = True, with_live_claims: bool = False
) -> dict[str, Any]:
    """Per-scene states of a cache split.

    ``with_live_claims`` adds ``live_claims``, the preparing scenes another job
    still holds (see ``live_claims``), which "Prepare remaining" leaves out.
    """
    cache = _real(cache_dir)
    dataset = _read_dataset(cache)
    fingerprint = dataset.get("raw_fingerprint", {})
    raw_check: dict[str, str | None] = {"state": "not_run", "reason": None}
    if refresh_stale and isinstance(fingerprint, dict):
        raw_root = dataset.get("raw_root")
        split = dataset.get("split")
        if isinstance(raw_root, str):
            root = Path(raw_root) / split if split else Path(raw_root)
            current = _fingerprint(
                root,
                max_entries=DEFAULT_MAX_ENTRIES,
                deadline=time.monotonic() + max(2.0, DEFAULT_TIMEOUT_S),
            )
            if _complete(current) and _complete(fingerprint):
                raw_check = {"state": "complete", "reason": None}
            else:
                raw_check = {"state": "incomplete", "reason": RAW_CHECK_INCOMPLETE}
            if _raw_changed(fingerprint, current):
                _mark_raw_stale(dataset)
    if refresh_stale:
        _mark_manifest_stale(cache, dataset)
    records = []
    for scene_id, record in sorted(dataset.get("scenes", {}).items()):
        item = _status_record(cache, record)
        item["scene_id"] = scene_id
        records.append(item)
    document: dict[str, Any] = {
        "schema": SCENE_STATUS_SCHEMA,
        "cache_root": str(cache),
        "adapter": dataset.get("adapter"),
        "raw_root": dataset.get("raw_root"),
        "split": dataset.get("split"),
        "updated_unix": dataset.get("updated_unix"),
        "raw_check": raw_check,
        "scenes": records,
    }
    if with_live_claims:
        document["live_claims"] = live_claims(dataset, now=time.time(), queued=_queued_jobs())
    return document


def _split_entries(
    adapter_name: str,
    raw_root: Path,
    *,
    max_scenes: int,
) -> list[dict[str, object]]:
    """Every split directory present at ``raw_root``, with its scene count.

    The Servers browser and the Dataset view's sidebar show *all* the splits a
    folder holds, not only the one detect chose (a tree with ``train`` and
    ``test`` lists both). Each entry carries the adapter that recognises that
    split, so the app can open it later without a second detect. Adapters
    without split directories (Griffin, DAIR-V2X-C) return an empty list.

    One listing per split directory, bounded by ``max_scenes``; no frame is
    listed and no file is read.
    """
    if adapter_name not in ("opv2v", "v2xset", "v2v4real"):
        return []
    order: list[str] = []
    for name in (*_SPLITS["opv2v"], *_SPLITS["v2xset"], *_SPLITS["v2v4real"]):
        if name not in order:
            order.append(name)
    base = raw_root.parent if raw_root.name in order and raw_root.is_dir() else raw_root
    entries: list[dict[str, object]] = []
    for name in order:
        if not (base / name).is_dir():
            continue
        try:
            names = _scene_dirs(base / name, max(1, max_scenes))
        except OSError:
            continue
        if _is_v2xset(base, names, name):
            recognised = "v2xset"
        elif is_v2v4real(base, names, name):
            recognised = "v2v4real"
        else:
            recognised = "opv2v"
        if name not in _SPLITS[recognised]:
            recognised = "opv2v"
        entries.append({"name": name, "scene_count": len(names), "adapter": recognised})
    return entries


def detect_cluster_dataset(
    path: str | Path, *, max_scenes: int = DEFAULT_MAX_SCENES
) -> dict[str, Any]:
    """Identify the built-in adapter and split for a raw cluster path."""
    candidate = _real(path)
    result: dict[str, Any] = {
        "schema": DETECT_SCHEMA,
        "path": str(candidate),
        "adapter": None,
        "raw_root": None,
        "split": None,
        "params": {},
        "licence": None,
        "scene_count": 0,
        "splits": [],
        "status": "none",
        "reason": None,
    }
    if not candidate.is_dir():
        result["reason"] = f"not a directory: {candidate}"
        return result

    griffin = candidate
    if not (griffin / "vehicle-side" / "scene_infos.json").is_file():
        griffin = candidate / "vehicle-side"
        griffin = griffin.parent if griffin.name == "vehicle-side" else candidate
    if (griffin / "vehicle-side" / "scene_infos.json").is_file() and (
        griffin / "drone-side" / "scene_infos.json"
    ).is_file():
        adapter_name = "griffin"
        raw_root = griffin
        split = None
        scene_names: list[str] = []
    elif is_dair_v2x_c(candidate):
        adapter_name = "dair-v2x-c"
        raw_root = candidate
        split = (
            "train"
            if (candidate / "DAIR-V2X-C_Complemented_Anno" / "train.json").is_file()
            else "val"
        )
        scene_names = []
    else:
        accepted = (*_SPLITS["opv2v"], *_SPLITS["v2xset"], *_SPLITS["v2v4real"])
        if candidate.name in accepted and candidate.is_dir():
            raw_root = candidate.parent
            split = candidate.name
        else:
            present = [name for name in accepted if (candidate / name).is_dir()]
            if not present:
                return result
            raw_root = candidate
            split = present[0]
        try:
            scene_names = _scene_dirs(raw_root / split, max(1, max_scenes))
        except OSError as exc:
            result["reason"] = f"cannot list {raw_root / split}: {exc.strerror or exc}"
            return result
        if _is_v2xset(raw_root, scene_names, split):
            adapter_name = "v2xset"
        elif is_v2v4real(raw_root, scene_names, split):
            adapter_name = "v2v4real"
        else:
            adapter_name = "opv2v"
        if split not in _SPLITS[adapter_name]:
            adapter_name = "opv2v"
    params = _params_for(adapter_name, raw_root, split)
    try:
        adapter = resolve_adapter(adapter_name)
        if split is None or adapter_name == "dair-v2x-c":
            scene_count = len(adapter.scenes(raw_root, params))
        else:
            # OPV2V/V2XSet: the split listing is the scene list. Listing every
            # agent's frames here took ~30 s on a cluster filesystem; index does it.
            scene_count = len(scene_names)
    except (RegistryError, SpecError, BuildError, OSError, ValueError) as exc:
        result["reason"] = str(exc)
        return result
    result.update(
        {
            "adapter": adapter_name,
            "raw_root": str(raw_root),
            "split": split,
            "params": params,
            "licence": _licence(adapter),
            "scene_count": min(scene_count, max_scenes),
            "splits": _split_entries(adapter_name, raw_root, max_scenes=max_scenes),
            "status": "ok",
            "reason": None,
        }
    )
    return result


def index_cluster_dataset(
    adapter_name: str,
    raw_root: str | Path,
    *,
    max_scenes: int = DEFAULT_MAX_SCENES,
    max_entries: int = DEFAULT_MAX_ENTRIES,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    split: str | None = None,
    progress: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Every scene of one split of a raw tree, metadata only. Writes nothing.

    ``progress`` receives, in order: ``{"event": "listing"}``, ``{"event":
    "scenes", "total": n}``, ``{"event": "checking", "entries": m}`` during the
    fingerprint walk (at most every ``CHECKING_EVERY_S`` seconds), ``{"event":
    "scene", "done": 0, "total": n}`` once the walk is over (so a slow first scene
    is not reported as a file check), and ``{"event": "scene", "done": k, "total":
    n, "scene_id": id}`` after each scene, an unreadable one included. The returned
    document is the same with or without it.
    """
    started = time.monotonic()
    deadline = started + max(1.0, timeout_s)
    notify = progress or (lambda _event: None)
    if adapter_name not in _BUILTIN:
        raise DatasetError(f"{adapter_name!r} is not a built-in cluster adapter")
    raw = _real(raw_root)
    if not raw.is_dir():
        raise DatasetError(f"raw root is not a directory: {raw}")
    errors: list[str] = []
    notify({"event": "listing"})
    if adapter_name == "dair-v2x-c":
        split = split or (
            "train" if (raw / "DAIR-V2X-C_Complemented_Anno" / "train.json").is_file() else "val"
        )
        params = _params_for(adapter_name, raw, split)
        adapter = resolve_adapter(adapter_name)
        refs = list(adapter.scenes(raw, params))
        scale_us = 0
        fingerprint_root = raw
        estimate_method = "not estimated: DAIR-V2X-C sensor tree is absent on the cluster"
    else:
        raw, split = _raw_and_split(adapter_name, raw, split)
        params = _params_for(adapter_name, raw, split)
        adapter = cast(ManifestAdapter, resolve_adapter(adapter_name))
        refs = list(adapter.scenes(raw, params, errors=errors))
        scale_us = adapter.spec.clock.scale_us or 0
        fingerprint_root = raw / split if split else raw
        estimate_method = "sum of file sizes under each scene directory, metadata only"
    if len(refs) > max_scenes:
        refs = refs[:max_scenes]
    total = len(refs)
    notify({"event": "scenes", "total": total})
    sizes: dict[str, int] = {}
    fingerprint = _fingerprint(
        fingerprint_root,
        max_entries=max_entries,
        deadline=min(deadline, time.monotonic() + max(1.0, timeout_s)),
        sizes=sizes,
        checking=(
            None
            if progress is None
            else lambda entries: notify({"event": "checking", "entries": entries})
        ),
    )
    notify({"event": "scene", "done": 0, "total": total})
    scenes: list[dict[str, Any]] = []
    estimated_cache_bytes = 0
    for done, ref in enumerate(refs, start=1):
        try:
            if adapter_name == "dair-v2x-c":
                dair_scene = adapter.load(raw, ref)  # type: ignore[union-attr]
                counts = {
                    "agents": len(dair_scene.agents),
                    "sensors": len(dair_scene.sensors),
                    "images": len(dair_scene.images),
                    "lidar": len(dair_scene.point_clouds),
                }
            else:
                counts = adapter.summarise(raw, ref)  # type: ignore[union-attr]
        except (CoperceiveError, ValueError, OSError) as exc:
            # One unreadable scene is an entry in errors, not a failed index.
            errors.append(_scene_error(ref.scene_id, exc))
            notify({"event": "scene", "done": done, "total": total, "scene_id": ref.scene_id})
            continue
        duration_s: float | None = None
        if scale_us:
            duration_s = round(len(ref.samples) * scale_us / 1_000_000, 6)
        scenes.append(
            {
                "scene_id": ref.scene_id,
                "sample_count": len(ref.samples),
                "duration_s": duration_s,
                "agent_count": counts.get("agents", 0),
                "sensors": {
                    "sensors": counts.get("sensors", 0),
                    "camera_samples": counts.get("images", 0),
                    "lidar_samples": counts.get("lidar", 0),
                },
                "raw": {"scene_id": ref.scene_id},
            }
        )
        if adapter_name == "dair-v2x-c":
            pass
        elif split and not fingerprint["truncated"]:
            estimated_cache_bytes += sizes.get(ref.scene_id, 0)
        else:
            scene_dir = raw / split / ref.scene_id if split else raw / ref.scene_id
            # Bounded by the same deadline: a truncated walk must not turn into
            # an unbounded one per scene (index then ran far past --timeout).
            estimated_cache_bytes += _directory_bytes(
                scene_dir, max_entries=50_000, deadline=deadline
            )
        notify({"event": "scene", "done": done, "total": total, "scene_id": ref.scene_id})
    return {
        "schema": INDEX_SCHEMA,
        "adapter": adapter_name,
        "raw_root": str(raw),
        "split": split,
        "params": params,
        "licence": _licence(adapter),
        "fingerprint": fingerprint,
        "cache": {
            "relative_path": cache_relative_path(adapter_name, raw, split),
        },
        "scene_count": len(scenes),
        "estimated_cache_bytes": estimated_cache_bytes,
        "estimated_cache_bytes_method": estimate_method,
        "scenes": scenes,
        "errors": errors,
        "truncated": len(refs) >= max_scenes,
        "elapsed_ms": round((time.monotonic() - started) * 1000.0, 3),
    }


__all__ = [
    "CACHE_DIR",
    "CACHE_SCHEMA",
    "CHECKING_EVERY_S",
    "DEFAULT_MAX_ENTRIES",
    "DEFAULT_MAX_SCENES",
    "DEFAULT_TIMEOUT_S",
    "DETECT_SCHEMA",
    "DatasetError",
    "INDEX_SCHEMA",
    "PREPARE_PROGRESS_SCHEMA",
    "SCENE_STATUS_SCHEMA",
    "cache_relative_path",
    "cache_split_dir",
    "dataset_status_document",
    "detect_cluster_dataset",
    "index_cluster_dataset",
    "prepare_cluster_dataset",
]
