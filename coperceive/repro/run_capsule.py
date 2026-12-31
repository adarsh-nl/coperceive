# SPDX-License-Identifier: Apache-2.0
"""A run's capsule for the viewer: ``<predictions>/<run_id>/capsule.json``, read only.

The viewer's predictions panel shows the capsule of the run it shows. This module reads
that file for the server route ``GET /api/predictions/{run_id}/capsule`` and nothing else
reads it for the viewer. The paper export (:mod:`coperceive.paper_capsules`) copies the same
file through :func:`read_run_document`. It never writes. For an opened result bundle the
bundle's own ``repro/card.json`` is that run's document instead (a capsule when the bundle
was exported with ``--capsule``, else a version 1 card).

The file is served only when all of these hold, and otherwise the answer says which one
failed and what to do:

- it is a regular file in the run folder itself: not a link, and neither the run folder
  nor any folder between it and the file is a link;
- it has at most :data:`SERVE_LIMIT` bytes;
- it is UTF-8 JSON text of one object, with no ``NaN`` or ``Infinity``, nested no deeper
  than :data:`MAX_DEPTH`;
- it is a repro card of version 1 or 2;
- :func:`coperceive.repro.export.check_card` accepts it (the schema of its version, the
  scan for paths, host and account names, and for a capsule the rules its schema cannot
  state, including both ids);
- it is the document of this run: a capsule's ``run.run_id`` is the run's id, and a version
  1 card's id is the one its exporter derives from the run's id.

Its scores are not compared with the run's current scores: that reads every scene of the
run, and the run folder of an opened bundle holds only the frames chosen for it.
``coperceive repro check FILE --predictions PREDICTIONS --run-id RUN`` compares them.

A run without the file is an answer too, with the command that writes one: what the
exporter needs depends on the run (see :func:`make_command`).
"""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import stat
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

from coperceive.errors import CoperceiveError
from coperceive.evaluation.predictions import (
    RUN_FILE,
    PredictionError,
    check_run_id,
    read_run_meta,
)
from coperceive.repro.capsule import array_run_id
from coperceive.repro.capsule_export import array_task, check_submitted_as, planned_spec_path
from coperceive.repro.export import check_card, version_1_card_id
from coperceive.repro.schema import CAPSULE_VERSION, SCHEMA_VERSION

#: The capsule's file name in a run folder.
CAPSULE_FILE = "capsule.json"
#: The repro card of an opened bundle, relative to the bundle's folder.
BUNDLE_CARD = ("repro", "card.json")
#: The largest file the route reads. A capsule holds the pooled scores and one fingerprint
#: per scene, not the scores of each scene, so it is far smaller than this.
SERVE_LIMIT = 4 * 1024 * 1024
#: The deepest nesting of objects and arrays the route reads. A capsule nests fewer than ten
#: levels; the bound keeps the checks, which recurse, far from the interpreter's limit.
MAX_DEPTH = 64

#: Why a run has no document, which decides the command that writes one:
#: ``job_spec`` a model run with its job spec, ``no_job_spec`` a model run without one,
#: ``no_provenance`` a run not made by ``coperceive model run`` (it can have only a version 1
#: card), ``bundle`` the run of an opened bundle (the sender exports it again).
MissingReason = Literal["job_spec", "no_job_spec", "no_provenance", "bundle"]


class CapsuleRouteError(CoperceiveError):
    """A capsule request that cannot be answered; ``status`` is its HTTP status."""

    def __init__(self, message: str, *, status: int) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class BundleCard:
    """The opened bundle the server shows: its folder and the run it carries."""

    folder: Path
    run_id: str


def bundle_card(open_report: str | Path | None, info: object) -> BundleCard | None:
    """The bundle behind ``coperceive serve --bundle-info``: the folder of its ``open.json``
    and the run that report names. ``None`` when the server shows no bundle."""
    if open_report is None or not isinstance(info, Mapping):
        return None
    run_id = cast(Mapping[str, object], info).get("run_id")
    if not isinstance(run_id, str) or not run_id:
        return None
    return BundleCard(folder=Path(open_report).resolve().parent, run_id=run_id)


def make_command(run_id: str, reason: MissingReason, *, bundle: bool = False) -> str:
    """The command that writes the missing document, with the run id quoted for a POSIX
    shell and ``SCENES`` and ``PREDICTIONS`` for the two folders. A run id that starts with
    ``-`` goes after ``--``, so it is not read as an option.

    The exporter refuses a capsule of a run without provenance, so such a run gets the
    version 1 card (no ``--capsule``), which the route serves from the same file; a run
    without its job spec gets ``--allow-no-job-spec``. For an opened bundle it is the
    sender's ``bundle export``, with ``--capsule`` unless the run has no provenance."""
    quoted = shlex.quote(run_id)
    capsule: list[str] = [] if reason == "no_provenance" else ["--capsule"]
    if bundle:
        options = ["--root", "SCENES", "--predictions", "PREDICTIONS", *capsule]
        options += ["-o", "results.cpbundle"]
        command = ["coperceive", "bundle", "export"]
    else:
        options = [*capsule, "--root", "SCENES", "--predictions", "PREDICTIONS"]
        if reason == "no_job_spec":
            options.append("--allow-no-job-spec")
        options += ["--out", f"PREDICTIONS/{quoted}/{CAPSULE_FILE}"]
        command = ["coperceive", "repro", "export"]
    if run_id.startswith("-"):
        return " ".join([*command, *options, "--", quoted])
    return " ".join([*command, quoted, *options])


def read_run_capsule(
    root: Path, run_id: str, bundle: BundleCard | None = None
) -> dict[str, object]:
    """The route's body for ``run_id`` under the predictions root ``root``.

    ``state`` is ``present`` (``capsule`` is the document, ``sha256`` and ``size_bytes``
    are the file's), ``missing`` (``command`` writes one, ``missing_reason`` says which
    command it is) or ``refused`` (``problem`` says why and what to do). A run id that
    fails the name rule is a 400 and a run without ``run.json`` a 404, as for the other
    prediction routes.
    """
    return read_run_document(root, run_id, bundle)[0]


def read_run_document(
    root: Path, run_id: str, bundle: BundleCard | None = None
) -> tuple[dict[str, object], bytes | None]:
    """:func:`read_run_capsule`'s body, and the bytes of the file it describes when
    ``state`` is ``present`` (else ``None``). The bytes are the ones that were checked, so a
    caller that copies the file writes exactly what ``sha256`` names."""
    try:
        check_run_id(run_id)
    except PredictionError as error:
        raise CapsuleRouteError(str(error), status=400) from error
    run_dir = root / run_id
    if not (run_dir / RUN_FILE).is_file():
        raise CapsuleRouteError(f"no run {run_id!r} under the predictions root", status=404)
    if bundle is not None and bundle.run_id == run_id:
        found = _read(bundle.folder, BUNDLE_CARD, run_id, "bundle")
        return (_missing(root, run_id, "bundle"), None) if found is None else found
    if run_dir.is_symlink():
        problem = (
            f"The run folder {run_id} is a link. The viewer reads a capsule only from a run "
            "folder that is itself under the predictions folder: move the run there."
        )
        return _refused(run_id, "run", problem), None
    found = _read(run_dir, (CAPSULE_FILE,), run_id, "run")
    return (_missing(root, run_id, "run"), None) if found is None else found


def _body(run_id: str, source: str, state: str, **fields: object) -> dict[str, object]:
    body: dict[str, object] = {
        "run_id": run_id,
        "state": state,
        "source": source,
        "schema_version": None,
        "sha256": None,
        "size_bytes": None,
        "capsule": None,
        "problem": None,
        "command": None,
        "missing_reason": None,
    }
    body.update(fields)
    return body


def _refused(run_id: str, source: str, problem: str) -> dict[str, object]:
    return _body(run_id, source, "refused", problem=problem)


def _missing(root: Path, run_id: str, source: str) -> dict[str, object]:
    """The answer for a run without the document: the command that writes one. It follows
    the exporter's own rules: a capsule needs the provenance ``coperceive model run``
    records in ``run.json``, and the job spec planning wrote beside the job script (of a task
    of a job array, the array's file, whose record names the array that made the run) unless
    ``--allow-no-job-spec`` is given. The job spec's place is only looked up, never read."""
    try:
        meta = read_run_meta(root, run_id)
    except PredictionError:
        return _refused(
            run_id,
            source,
            f"This run has no capsule, and its {RUN_FILE} cannot be read, so the viewer cannot "
            "tell which command writes one. Write the run again, then export its capsule.",
        )
    reason: MissingReason
    if not meta.provenance:
        reason = "no_provenance"
    elif source == "bundle":
        reason = "bundle"
    elif _has_spec(root, run_id, meta.provenance):
        reason = "job_spec"
    elif meta.provenance.get("repair") is not None:
        problem = (
            "This run has no capsule here, and no job spec that is known to be its own (a copy "
            "that Open predictions made leaves it out). The run was made with --repair, and only "
            "the job spec names the repair, so no capsule can be written from this folder alone. "
            "Write it where the run was made with coperceive repro export --capsule, or pass the "
            "job spec's path with --job-spec. A run that never had a job spec gets no capsule: "
            f"its {RUN_FILE} and repair.json files are its record."
        )
        return _refused(run_id, source, problem)
    else:
        reason = "no_job_spec"
    command = make_command(run_id, reason, bundle=source == "bundle")
    return _body(run_id, source, "missing", command=command, missing_reason=reason)


def _has_spec(root: Path, run_id: str, provenance: Mapping[str, object]) -> bool:
    try:
        path, task = planned_spec_path(root, run_id, provenance), array_task(provenance)
        if task is not None:
            check_submitted_as(root, array_run_id(run_id) or run_id, task.job_id)
    except CoperceiveError:  # not shown to be the task's: only a description can be exported
        return False
    return path is not None and path.exists()


def _read(
    folder: Path, parts: tuple[str, ...], run_id: str, source: str
) -> tuple[dict[str, object], bytes | None] | None:
    """The answer for the file at ``folder/parts`` with the bytes it was read from, or
    ``None`` when there is no file."""
    name = "/".join(parts)
    where = "in the bundle" if source == "bundle" else "in the run folder"
    data = _file_bytes(folder, parts, where)
    if data is None:
        return None
    if isinstance(data, str):
        return _refused(run_id, source, data), None
    checked = _checked(data, run_id)
    if isinstance(checked, str):
        return _refused(run_id, source, f"{name} {where} {checked}"), None
    body = _body(
        run_id,
        source,
        "present",
        schema_version=checked.get("schema_version"),
        sha256=hashlib.sha256(data).hexdigest(),
        size_bytes=len(data),
        capsule=checked,
    )
    return body, data


def _file_bytes(folder: Path, parts: tuple[str, ...], where: str) -> bytes | str | None:
    """The bytes of the file at ``folder/parts``, the sentence that says why it is not read,
    or ``None`` when there is no file."""
    name = "/".join(parts)
    path = folder.joinpath(*parts)
    for index in range(1, len(parts)):
        between = folder.joinpath(*parts[:index])
        if between.is_symlink():
            return (
                f"{'/'.join(parts[:index])} {where} is a link, and the viewer does not follow "
                "a link to a capsule."
            )
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    except OSError as error:
        return f"{name} {where} cannot be read ({error.strerror or error})."
    if stat.S_ISLNK(info.st_mode):
        return (
            f"{name} {where} is a link. The viewer reads only a file that is itself there: "
            "copy the capsule there instead of linking to it."
        )
    if not stat.S_ISREG(info.st_mode):
        return f"{name} {where} is not a file."
    if not path.resolve().is_relative_to(folder.resolve()):
        return f"{name} {where} leaves the folder it is in."
    data = capsule_bytes(path, info)
    return f"{name} {where} {data}" if isinstance(data, str) else data


def capsule_bytes(path: Path, seen: os.stat_result) -> bytes | str:
    """The file's bytes, or what stops them being read. It is opened without following a
    link and must still be the file that was looked at, so a file swapped for a link in
    between is refused."""
    if seen.st_size > SERVE_LIMIT:
        return _too_large(seen.st_size)
    # O_NONBLOCK: a file swapped for a FIFO in between must not hold the reader until
    # someone writes to it (it changes nothing for a regular file).
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    flags |= getattr(os, "O_BINARY", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError as error:
        return f"cannot be read ({error.strerror or error})."
    with os.fdopen(descriptor, "rb") as handle:
        opened = os.fstat(handle.fileno())
        same = (opened.st_dev, opened.st_ino) == (seen.st_dev, seen.st_ino)
        if not same or not stat.S_ISREG(opened.st_mode):
            return "changed while it was read. Open the capsule again."
        data = handle.read(SERVE_LIMIT + 1)
    if len(data) > SERVE_LIMIT:
        return _too_large(len(data))
    return data


def _too_large(size: int) -> str:
    return (
        f"has {size} bytes, more than the {SERVE_LIMIT} the viewer reads. A capsule is much "
        "smaller: export it again with `coperceive repro export RUN --capsule`."
    )


def _no_constant(name: str) -> object:
    raise ValueError(f"{name} is not a JSON number")


def _checked(data: bytes, run_id: str) -> dict[str, object] | str:
    """The checked document, or what is wrong with it."""
    try:
        loaded: object = json.loads(data.decode("utf-8"), parse_constant=_no_constant)
    except RecursionError:
        return "is nested too deeply to be read as JSON. Export the capsule again."
    except ValueError as error:
        return f"is not JSON text ({error}). Export the capsule again."
    if not isinstance(loaded, dict):
        return "is not a JSON object. Export the capsule again."
    document = cast(dict[str, object], loaded)
    if _deeper_than(document, MAX_DEPTH):
        return "is nested too deeply to be read as JSON. Export the capsule again."
    version = document.get("schema_version")
    if type(version) is int and version > CAPSULE_VERSION:
        return (
            f"is a repro card of version {version}, written by a newer coperceive than this "
            "viewer's, which reads versions 1 and 2. Update coperceive to view it."
        )
    if type(version) is not int or version not in (SCHEMA_VERSION, CAPSULE_VERSION):
        return (
            "has no repro card version the viewer reads (schema_version must be 1 or 2). "
            "Export the capsule again."
        )
    problems = check_card(document)
    if problems:
        more = len(problems) - 1
        extra = f" ({more} more {'problem' if more == 1 else 'problems'})" if more else ""
        return (
            f"fails its check: {problems[0]}{extra}. Export the capsule again, and run "
            "`coperceive repro check` on the file to see every problem."
        )
    if version == CAPSULE_VERSION:
        run = document.get("run")
        owner = cast(dict[str, object], run).get("run_id") if isinstance(run, dict) else None
        if owner != run_id:
            return (
                f"is the capsule of run {owner}, not of run {run_id}. Export the capsule of "
                "this run into its own folder."
            )
        return document
    created = document.get("created_utc")
    predictions = document.get("predictions_sha256")
    if not isinstance(created, str) or not (predictions is None or isinstance(predictions, str)):
        return "is a version 1 repro card without its creation time. Export the card again."
    if document.get("id") != version_1_card_id(run_id, created, predictions):
        return (
            f"is a version 1 repro card whose id is not that of run {run_id}: it is the card "
            "of another run, or it was edited. Export the card of this run into its own folder."
        )
    return document


def _deeper_than(value: object, limit: int) -> bool:
    """Whether ``value`` nests objects and arrays more than ``limit`` levels deep, measured
    without recursion (the JSON reader of Python 3.12 and later accepts deeper documents
    than the interpreter's recursion limit, which the checks would then reach)."""
    stack: list[tuple[object, int]] = [(value, 1)]
    while stack:
        item, depth = stack.pop()
        children: Iterable[object]
        if isinstance(item, dict):
            children = cast(dict[str, object], item).values()
        elif isinstance(item, list):
            children = cast(list[object], item)
        else:
            continue
        if depth > limit:
            return True
        stack.extend((child, depth + 1) for child in children)
    return False
