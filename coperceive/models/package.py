# SPDX-License-Identifier: Apache-2.0
"""``coperceive model package``: one checkpoint of a training run as the archive a model run
loads, with a provenance file beside it (docs/design/v02-a4-training-runs.md, part a4b).

The archive holds the run folder's files that the plugin's ``train.writes.package.files``
names, then the checkpoint, flat and in that order, stored without compression and with
fixed times and modes, so the same files always give the same bytes. Nothing else of the
run folder goes in: the training's event files, whose names carry the name of the machine
that trained, stay out. Nothing is imported or unpickled. A checkpoint whose plugin says it
is a zip archive is read as one (its directory and the checksum of every member), so a file
that is still being written, or that a stopped job cut off, is refused.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import stat
import zipfile
import zlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import IO, cast

from coperceive.errors import CoperceiveError
from coperceive.models.batch import utc_now
from coperceive.models.curve import (
    CURVE_FILE,
    Checkpoint,
    CurvePoint,
    best_checkpoint,
    list_checkpoints,
    read_curve,
)
from coperceive.models.slurm import SLURM_DIR, SlurmError, validate_run_id
from coperceive.models.spec import Manifest, TrainPackage
from coperceive.repro.schema import fits

PACKAGE_FORMAT = "coperceive-packaged-checkpoint"
PACKAGE_VERSION = 1
PROVENANCE_SUFFIX = ".provenance.json"
# The bound the capsule export puts on a checkpoint it hashes.
MAX_CHECKPOINT_BYTES = 64 * 1024**3
_PROVENANCE_MAX_BYTES = 1024 * 1024
_ZIP_TIME = (1980, 1, 1, 0, 0, 0)
_CHUNK = 1 << 20
_EXPERIMENT_ID = re.compile(r"exp-[a-f0-9]{12}")


class PackageError(CoperceiveError):
    """A checkpoint could not be packaged; the message says what to do."""


@dataclass(frozen=True)
class Packaged:
    archive: Path
    provenance: Path
    document: Mapping[str, object]
    lines: tuple[str, ...]  # what the command prints


def archive_name(run_id: str, checkpoint: str) -> str:
    """``<run id>-<checkpoint file name without its suffix>.zip``."""
    return f"{run_id}-{Path(checkpoint).stem}.zip"


def provenance_path(archive: Path) -> Path:
    """The provenance file beside an archive: its name with ``.provenance.json`` for ``.zip``."""
    return archive.with_name(archive.stem + PROVENANCE_SUFFIX)


def package_checkpoint(
    manifest: Manifest,
    out_root: Path,
    run_id: str,
    to: Path,
    *,
    checkpoint: str | None = None,
    reuse: bool = False,
) -> Packaged:
    """Write the archive of one checkpoint of ``<out_root>/<run_id>`` and its provenance file
    into ``to``. Everything that can refuse is checked before a file is written. With
    ``reuse`` an archive that is already there is taken as it is when it is this checkpoint's
    (``_existing``), and nothing is written."""
    train = manifest.train
    if train is None:
        raise PackageError(
            f"The {manifest.name} plugin does not declare training (its manifest has no train "
            "block), so it has no training checkpoints to package."
        )
    package = train.package
    if package is None:
        raise PackageError(
            f"The {manifest.name} plugin's train block does not say what model run loads as a "
            "checkpoint (it has no writes.package), so coperceive cannot package one. Give "
            "model run the checkpoint as the plugin's documentation says."
        )
    run_dir = out_root.resolve() / run_id
    if not run_dir.is_dir():
        raise PackageError(
            f"{run_dir} is not a folder, so it holds no training run. Check --out and "
            "--run-id: model train writes its run into <out>/<run-id>."
        )
    found = list_checkpoints(run_dir, train.checkpoints)
    curve_path = run_dir / CURVE_FILE
    curve = read_curve(curve_path) if curve_path.is_file() else None
    points = curve.points if curve is not None else ()
    metric, better = train.curve.validation_metric, train.curve.better
    if checkpoint is None:
        chosen, reason = best_checkpoint(found, points, metric, better)
        if chosen is None:
            raise PackageError(
                f"{run_dir} has no best checkpoint: {reason}. Name the one to package with "
                "--checkpoint FILE_NAME ('coperceive model checkpoints' lists them)."
            )
        how = "best"
    else:
        chosen = next((item for item in found if item.name == checkpoint), None)
        if chosen is None:
            listed = ", ".join(item.name for item in found) or "none"
            raise PackageError(
                f"{run_dir} holds no checkpoint file named {checkpoint!r} (its checkpoints: "
                f"{listed}). Name one of them with --checkpoint, as model checkpoints lists "
                "them."
            )
        how, reason = "named", "named with --checkpoint"
    source = run_dir / chosen.name
    _check_whole(source, chosen, package, manifest.name)
    members: list[tuple[str, Path]] = []
    for name in package.files:
        path = run_dir / name
        if path.is_symlink() or not path.is_file():
            raise PackageError(
                f"{path} is missing or not a plain file, and the {manifest.name} plugin's "
                "archive holds it beside the checkpoint. A training that ended normally writes "
                "it; check that this is the right run folder."
            )
        members.append((name, path))
    members.append((chosen.name, source))
    to.mkdir(parents=True, exist_ok=True)
    archive = to / archive_name(run_id, chosen.name)
    provenance = provenance_path(archive)
    present = [target for target in (archive, provenance) if os.path.lexists(target)]
    model = curve.header.get("model") if curve is not None else None
    said = f"{chosen.name} (epoch {chosen.epoch}) of run {run_id}: {how}, {reason}"
    if present and reuse:
        recorded = _existing(archive, provenance, members, manifest.name, run_id)
        packed = cast(dict[str, object], recorded["archive"])
        lines = (
            f"reused {archive}",
            f"reused {provenance}",
            f"already packaged: {said}",
            *_use_lines(manifest, model, archive, packed),
        )
        return Packaged(archive, provenance, recorded, lines)
    if present:
        raise PackageError(
            f"{present[0]} exists, and model package never writes over a file. Move it away, "
            "or choose another --to."
        )
    digests = _write_archive(archive, members, chosen.size_bytes)
    sha256, md5, size = _digests(archive)
    submitted = _submission(out_root.resolve(), run_id)
    document: dict[str, object] = {
        "format": PACKAGE_FORMAT,
        "format_version": PACKAGE_VERSION,
        "plugin": manifest.name,
        "model": model if isinstance(model, str) else None,
        "run_id": run_id,
        "experiment_id": submitted.get("experiment_id"),
        "job_id": submitted.get("job_id"),
        "chosen": how,
        "reason": reason,
        "metric": metric,
        "better": better,
        "checkpoint": {
            "file_name": chosen.name,
            "epoch": chosen.epoch,
            "size_bytes": chosen.size_bytes,
            "sha256": digests[chosen.name],
            "validation": validation_values(points, metric).get(chosen.epoch),
        },
        "files": [{"file_name": name, "sha256": digests[name]} for name in package.files],
        "archive": {
            "file_name": archive.name,
            "size_bytes": size,
            "sha256": sha256,
            "md5": md5,
            "members": [name for name, _path in members],
        },
        "created_utc": utc_now(),
    }
    try:
        with provenance.open("x", encoding="utf-8") as handle:
            handle.write(json.dumps(document, indent=2, sort_keys=True) + "\n")
    except OSError as exc:
        raise PackageError(
            f"{archive} was written, but its provenance file {provenance} could not be "
            f"({exc}). Remove the archive and package again."
        ) from None
    block = cast(dict[str, object], document["archive"])
    lines = (
        f"wrote {archive}",
        f"wrote {provenance}",
        f"packaged {said}",
        *_use_lines(manifest, model, archive, block),
    )
    return Packaged(archive, provenance, document, lines)


def _use_lines(
    manifest: Manifest, model: object, archive: Path, info: Mapping[str, object]
) -> tuple[str, str]:
    """How the archive is used: the options that name it, and the experiment's block."""
    option = _checkpoint_option(manifest, model)
    block = {key: info[key] for key in ("file_name", "sha256", "md5", "size_bytes")}
    return (
        f"evaluate it with model run --option {shlex.quote(f'{option}={archive}')}, or in an "
        f"experiment with --bind {shlex.quote(f'option-{option}={archive}')}",
        "the experiment's checkpoint block: " + json.dumps(block, sort_keys=True),
    )


def _existing(
    archive: Path,
    provenance: Path,
    members: Sequence[tuple[str, Path]],
    plugin: str,
    run_id: str,
) -> dict[str, object]:
    """The provenance of the archive that is already there, when both are this checkpoint's;
    refused otherwise. The archive must hold exactly the files the run folder has now, byte
    for byte (their sha256 is computed on both sides), and its own name, size, sha256 and md5
    must be the ones its provenance file records for this plugin and run."""
    advice = "Move both files away and package again, or choose another --to."
    for target in (archive, provenance):
        if target.is_symlink() or not target.is_file():
            raise PackageError(
                f"{target} is missing or not a plain file, while the file beside it exists, so "
                f"the package cannot be used again. {advice}"
            )
    try:
        with provenance.open("rb") as handle:
            recorded: object = json.loads(handle.read(_PROVENANCE_MAX_BYTES).decode("utf-8"))
    except (OSError, ValueError):
        recorded = None
    document = cast(dict[str, object], recorded) if isinstance(recorded, dict) else {}
    sha256, md5, size = _digests(archive)
    names = [name for name, _path in members]
    if (
        document.get("format") != PACKAGE_FORMAT
        or document.get("format_version") != PACKAGE_VERSION
        or document.get("plugin") != plugin
        or document.get("run_id") != run_id
        or document.get("archive")
        != {
            "file_name": archive.name,
            "size_bytes": size,
            "sha256": sha256,
            "md5": md5,
            "members": names,
        }
    ):
        raise PackageError(
            f"{archive} exists, but {provenance.name} beside it does not describe it as a "
            f"package of run {run_id}, so it is not used. {advice}"
        )
    try:
        with zipfile.ZipFile(archive) as bundle:
            same = bundle.namelist() == names
            for name, path in members if same else ():
                with bundle.open(name) as packed, path.open("rb") as source:
                    same = same and _sha256(packed) == _sha256(source)
    except (zipfile.BadZipFile, OSError, EOFError, ValueError, RuntimeError, zlib.error):
        same = False
    if not same:
        raise PackageError(
            f"{archive} exists, but it does not hold the files the run folder has now: "
            f"{names[-1]} or a file beside it was written again since. {advice}"
        )
    return document


def validation_values(points: Sequence[CurvePoint], metric: str) -> dict[int, float]:
    """The first finite validation value of ``metric`` for each epoch, as the best-checkpoint
    rule reads them."""
    values: dict[int, float] = {}
    for point in points:
        value = point.values.get(metric) if point.kind == "validation" else None
        if value is not None and point.epoch not in values:
            values[point.epoch] = value
    return values


def _check_whole(source: Path, chosen: Checkpoint, package: TrainPackage, plugin: str) -> None:
    """Refuse a checkpoint that cannot be whole: empty, too large to hash, or, for a plugin
    whose checkpoints are zip archives, one that does not read as a complete archive."""
    advice = (
        "A checkpoint that is still being written, or that a stopped job cut off, looks like "
        "this. Wait until the training has written it, or name an earlier one with "
        "--checkpoint."
    )
    if chosen.size_bytes == 0:
        raise PackageError(f"{source} is empty, so it is not a whole checkpoint. {advice}")
    if chosen.size_bytes > MAX_CHECKPOINT_BYTES:
        raise PackageError(
            f"{source} has {chosen.size_bytes} bytes, more than the {MAX_CHECKPOINT_BYTES} "
            "bytes coperceive packages."
        )
    if package.checkpoint_format != "zip":
        return
    try:
        with zipfile.ZipFile(source) as bundle:
            declared = sum(member.file_size for member in bundle.infolist())
            if declared > MAX_CHECKPOINT_BYTES:
                raise PackageError(
                    f"{source} declares {declared} bytes inside, more than the "
                    f"{MAX_CHECKPOINT_BYTES} bytes coperceive reads; it is not a checkpoint "
                    "this command packages."
                )
            damaged = bundle.testzip()
    except PackageError:
        raise
    except (zipfile.BadZipFile, OSError, EOFError, ValueError, RuntimeError, zlib.error) as exc:
        # RuntimeError includes NotImplementedError: a member stored with a compression
        # method the standard library cannot read.
        raise PackageError(
            f"{source} is not a whole checkpoint: the {plugin} plugin's checkpoints are zip "
            f"archives, and this one does not read as one ({exc}). {advice}"
        ) from None
    if damaged is not None:
        raise PackageError(
            f"{source} is not a whole checkpoint: its member {damaged!r} does not match its "
            f"checksum. {advice}"
        )


def _write_archive(
    archive: Path, members: Sequence[tuple[str, Path]], checkpoint_size: int
) -> dict[str, str]:
    """Write ``archive`` through a ``.partial`` file renamed at the end; the sha256 of each
    member as it was copied. The checkpoint (the last member) must still have its size."""
    partial = archive.with_name(archive.name + ".partial")
    digests: dict[str, str] = {}
    copied = 0
    try:
        with zipfile.ZipFile(partial, "x", compression=zipfile.ZIP_STORED) as bundle:
            for name, path in members:
                info = zipfile.ZipInfo(name, date_time=_ZIP_TIME)
                info.create_system = 3  # the same bytes on every system
                info.external_attr = (stat.S_IFREG | 0o644) << 16
                digest = hashlib.sha256()
                copied = 0
                large = path.stat().st_size >= zipfile.ZIP64_LIMIT
                with path.open("rb") as source, bundle.open(info, "w", force_zip64=large) as sink:
                    for block in iter(lambda: source.read(_CHUNK), b""):
                        digest.update(block)
                        sink.write(block)
                        copied += len(block)
                digests[name] = digest.hexdigest()
        if copied != checkpoint_size:
            raise PackageError(
                f"{members[-1][1]} changed while it was packaged ({checkpoint_size} bytes "
                f"before, {copied} copied), so it is still being written. Wait until the "
                "training has written it, then package again."
            )
        os.replace(partial, archive)
    except FileExistsError:
        raise PackageError(
            f"{partial} exists: an earlier package of this checkpoint stopped before it "
            "ended. Remove that file and package again."
        ) from None
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    return digests


def _sha256(handle: IO[bytes]) -> str:
    digest = hashlib.sha256()
    for block in iter(lambda: handle.read(_CHUNK), b""):
        digest.update(block)
    return digest.hexdigest()


def _digests(path: Path) -> tuple[str, str, int]:
    """sha256, md5 and size of a file, read once."""
    sha256, md5 = hashlib.sha256(), hashlib.md5(usedforsecurity=False)
    size = 0
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(_CHUNK), b""):
            sha256.update(block)
            md5.update(block)
            size += len(block)
    return sha256.hexdigest(), md5.hexdigest(), size


def _submission(out_root: Path, run_id: str) -> dict[str, object]:
    """The experiment id and job id of a training that ``experiment train`` submitted, from
    its submission record; empty for a run started by ``model train``."""
    path = out_root / SLURM_DIR / f"{run_id}.submission.json"
    try:
        record: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    data = cast(dict[str, object], record) if isinstance(record, dict) else {}
    if data.get("kind") != "train" or data.get("run_id") != run_id:
        return {}
    experiment = data.get("experiment")
    block = cast(dict[str, object], experiment) if isinstance(experiment, dict) else {}
    identity, job_id = block.get("id"), data.get("job_id")
    return {
        "experiment_id": identity if isinstance(identity, str) else None,
        "job_id": job_id if isinstance(job_id, str) and job_id.isdigit() else None,
    }


def _checkpoint_option(manifest: Manifest, model: object) -> str:
    spec = manifest.models.get(model) if isinstance(model, str) else None
    if spec is not None and spec.checkpoint is not None:
        return spec.checkpoint.option
    return "checkpoint"


def provenance_note(checkpoint: Path) -> str | None:
    """A plan's note about a bound checkpoint that ``model package`` wrote: which training
    run and checkpoint it holds. None when no provenance file is beside it."""
    path = provenance_path(checkpoint)
    if not path.is_file():
        return None
    try:
        with path.open("rb") as handle:
            document: object = json.loads(handle.read(_PROVENANCE_MAX_BYTES).decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        document = None
    data = cast(dict[str, object], document) if isinstance(document, dict) else {}
    archive = data.get("archive")
    packed = data.get("checkpoint")
    if (
        data.get("format") != PACKAGE_FORMAT
        or data.get("format_version") != PACKAGE_VERSION
        or not isinstance(archive, dict)
        or not isinstance(packed, dict)
    ):
        return f"{path.name} beside the checkpoint is not a provenance file of model package"
    archive_info = cast(dict[str, object], archive)
    packed_info = cast(dict[str, object], packed)
    size = checkpoint.stat().st_size if checkpoint.is_file() else None
    if archive_info.get("file_name") != checkpoint.name or archive_info.get("size_bytes") != size:
        return (
            f"{path.name} beside the checkpoint describes another file (another name or size), "
            "so it says nothing about this one"
        )
    # The note is printed just above the job script the user reads before submitting, so a
    # value goes into it only in its own format, never as text that could start a line.
    run_id, experiment = data.get("run_id"), data.get("experiment_id")
    chosen, reason = data.get("chosen"), data.get("reason")
    file_name, epoch = packed_info.get("file_name"), packed_info.get("epoch")
    sha256 = archive_info.get("sha256")
    experiment_fits = experiment is None or (
        isinstance(experiment, str) and _EXPERIMENT_ID.fullmatch(experiment) is not None
    )
    if not (
        _is_run_id(run_id)
        and experiment_fits
        and chosen in ("best", "named")
        and isinstance(reason, str)
        and fits(reason, "label")
        and isinstance(file_name, str)
        and fits(file_name, "name")
        and isinstance(epoch, int)
        and not isinstance(epoch, bool)
        and epoch >= 0
        and isinstance(sha256, str)
        and fits(sha256, "sha256")
    ):
        return f"{path.name} beside the checkpoint is not a provenance file of model package"
    return (
        f"checkpoint {checkpoint.name} was packaged from training run {run_id} "
        f"(experiment {experiment or 'none recorded'}): {file_name} of epoch {epoch}, "
        f"{chosen}, {reason}; the archive's sha256 {sha256} is not computed again when planning"
    )


def _is_run_id(value: object) -> bool:
    """Whether ``value`` is a run id ``model run`` and ``model train`` take."""
    if not isinstance(value, str):
        return False
    try:
        validate_run_id(value)
    except SlurmError:
        return False
    return True


__all__ = [
    "PACKAGE_FORMAT",
    "PACKAGE_VERSION",
    "PackageError",
    "Packaged",
    "archive_name",
    "package_checkpoint",
    "provenance_note",
    "provenance_path",
    "validation_values",
]
