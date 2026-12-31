# SPDX-License-Identifier: Apache-2.0
"""The routes behind **Export labels…** in the viewer's Edit boxes card.

``POST`` starts a check, which writes nothing, or an export of one patch: the functions of
``coperceive patches export`` (:mod:`coperceive.patches.export`), in a thread of their own. ``GET``
says what the dataset's label format holds and how the last check or export went. One runs at
a time in a server. It does not need the page that started it, but it ends with the server,
which the desktop app stops when the viewer window is closed or another dataset is opened.

These routes take two folders from outside the served root. Both are named only in the body of
a ``POST``, which the server's guard lets through only with its token, or without one only for
this computer's own names, and only with the header that a page of another origin cannot send.
``GET`` takes no folder and touches none that a request named. A server that listens beyond
this computer refuses them (``network``).
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Literal

from fastapi import FastAPI
from pydantic import BaseModel, ConfigDict, StrictBool, StrictInt, StrictStr

from coperceive.model import Scene
from coperceive.patches.export import (
    LabelExport,
    check_labels,
    export_labels,
    label_dataset,
    label_params,
)
from coperceive.patches.files import PatchConflict, read_patch_file
from coperceive.patches.format import PatchError, counted, load_patch
from coperceive.patches.label_formats import LABEL_FORMATS

_NETWORK = (
    "This server also answers other computers, so it takes no folder from a page. On the "
    "computer that holds the raw dataset, `coperceive patches export` writes the same labels."
)


class LabelExportRequest(BaseModel):
    """Check an export (``write`` false: nothing is written) or make it. ``raw`` is the raw
    dataset's folder and ``out`` the folder to create, both full paths on the server's
    computer. ``expected_entries`` is the number of log entries of the patch as the client
    last read it (409 when it changed). With ``leave_out`` what the format cannot hold is
    left out; without it such an export is refused."""

    model_config = ConfigDict(extra="forbid")
    expected_entries: StrictInt
    write: StrictBool
    raw: StrictStr
    out: StrictStr
    params: dict[str, StrictStr]
    leave_out: StrictBool = False


class LabelExportFormat(BaseModel):
    """What the dataset's label files hold, in the words of the guide's table."""

    dataset: str
    files: str
    whose: str
    track_id: str
    category: str
    tilt: str
    visibility: str


class LabelExportParam(BaseModel):
    """A parameter of the dataset's adapter; ``recorded`` is the scene's value, if it has one."""

    name: str
    recorded: str | None


class LabelExportLeftOut(BaseModel):
    agent_id: str
    time_us: int
    box: str
    what: str
    reason: str


class LabelExportOutcome(BaseModel):
    """What was written, or after a check what would be, with ``left_out`` left out."""

    files: int
    files_changed: int
    kept: int
    changed: int
    added: int
    deleted: int
    left_out: list[LabelExportLeftOut]
    fields_kept: list[str]
    fields_emptied: list[str]
    keyframe_marks_not_written: int
    holds_ids: bool


class LabelExportRun(BaseModel):
    """A check or an export for the patch with ``entries`` log entries. ``raw`` and ``out``
    are as they were given, ``folder`` is ``out`` as a full path. ``problem`` says why a
    failed one was refused or stopped; no folder of that name was made."""

    state: Literal["running", "done", "failed"]
    write: bool
    scene_id: str
    patch_id: str
    entries: int
    raw: str
    out: str
    params: dict[str, str]
    folder: str
    outcome: LabelExportOutcome | None
    problem: str | None


class LabelExportView(BaseModel):
    """``unavailable`` says why the labels of this scene cannot be exported here. ``run`` is
    the server's last check or export, which may be one of another patch."""

    scene_id: str
    patch_id: str
    entries: int
    unavailable: str | None
    format: LabelExportFormat | None
    params: list[LabelExportParam]
    run: LabelExportRun | None


class LabelExports:
    """The last check or export of a server, and the thread it runs in: one at a time."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._run: LabelExportRun | None = None

    @property
    def last(self) -> LabelExportRun | None:
        with self._lock:
            return self._run

    def start(self, run: LabelExportRun, work: Callable[[], LabelExport]) -> None:
        """Start ``work``; :class:`PatchConflict` while another one runs."""
        with self._lock:
            now = self._run
            if now is not None and now.state == "running":
                what = "an export" if now.write else "a check"
                raise PatchConflict(
                    f"{what} of patch {now.patch_id} of scene {now.scene_id} is running, and "
                    "only one runs at a time. Wait until it has ended, then try again."
                )
            # A daemon: closing the app does not wait for it. An export that is cut off leaves
            # its hidden .partial folder, never one with the final name.
            thread = threading.Thread(
                target=self._work, args=(run, work), name="label-export", daemon=True
            )
            thread.start()
            self._run = run

    def _work(self, run: LabelExportRun, work: Callable[[], LabelExport]) -> None:
        try:
            ended = run.model_copy(update={"state": "done", "outcome": _outcome(work())})
        except PatchError as error:
            ended = run.model_copy(update={"state": "failed", "problem": str(error)})
        except Exception as error:  # the state must never stay "running"
            problem = (
                f"The {'export' if run.write else 'check'} stopped ({type(error).__name__}: "
                f"{error}). No folder was made. Check that the scene is whole (`coperceive "
                "validate`) and that both folders can be read, then try again."
            )
            ended = run.model_copy(update={"state": "failed", "problem": problem})
        with self._lock:
            self._run = ended


def _outcome(result: LabelExport) -> LabelExportOutcome:
    return LabelExportOutcome(
        files=len(result.files),
        files_changed=sum(1 for f in result.files if f.changed or f.added or f.deleted),
        kept=result.total("kept"),
        changed=result.total("changed"),
        added=result.total("added"),
        deleted=result.total("deleted"),
        left_out=[LabelExportLeftOut(**asdict(item)) for item in result.left_out],
        fields_kept=list(result.fields_kept),
        fields_emptied=list(result.fields_emptied),
        keyframe_marks_not_written=result.keyframe_marks_not_written,
        holds_ids=LABEL_FORMATS[result.dataset].holds_ids,
    )


def _folder(text: str, what: str) -> Path:
    """A folder a page named. A relative one is refused: it would mean a place under the
    folder that the server was started in, which the page does not show."""
    if not text.strip() or "\0" in text:
        raise PatchError(f"The {what} is missing. Give its full path.")
    try:
        path = Path(text).expanduser()
    except RuntimeError:  # no such user or no home folder: "~" is then not a full path
        path = Path(text)
    if not path.is_absolute():
        raise PatchError(
            f"The {what} {text!r} is not a full path. Give the whole path, from the top of the "
            "disk or from ~ for your home folder."
        )
    return path


def add_label_export_routes(
    app: FastAPI,
    *,
    scene_of: Callable[[str], Scene],
    call: Callable[[Callable[[], dict[str, object]]], dict[str, object]],
    network: bool,
) -> None:
    """Add the routes to ``app``. ``scene_of`` finds a scene whose patches the app keeps and
    ``call`` answers a refusal, as in the other patch routes (:mod:`coperceive.app.server`)."""
    runs = LabelExports()
    root: Path = app.state.root
    route = "/api/scenes/{scene_id}/patches/{patch_id}/label-export"

    def dataset_of(scene: Scene) -> str:
        if network:
            raise PatchError(_NETWORK)
        return label_dataset(root / scene.scene_id)

    def view(scene: Scene, patch_id: str) -> dict[str, object]:
        patch = read_patch_file(root, scene.scene_id, patch_id)[2]
        held, unavailable, params = None, None, dict[str, str | None]()
        try:
            dataset = dataset_of(scene)
        except PatchError as error:
            unavailable = str(error)
        else:
            row = asdict(LABEL_FORMATS[dataset])
            words = {name: row[name] for name in LabelExportFormat.model_fields if name in row}
            held = LabelExportFormat(dataset=dataset, **words)
            params = label_params(dataset, scene)
        return LabelExportView(
            scene_id=scene.scene_id,
            patch_id=patch_id,
            entries=len(patch.history),
            unavailable=unavailable,
            format=held,
            params=[LabelExportParam(name=name, recorded=value) for name, value in params.items()],
            run=runs.last,
        ).model_dump()

    @app.get(route, response_model=LabelExportView)
    def label_export(scene_id: str, patch_id: str) -> dict[str, object]:
        """What the scene's label format holds, and the last check or export of this server."""
        scene = scene_of(scene_id)
        return call(lambda: view(scene, patch_id))

    @app.post(route, response_model=LabelExportView)
    def start_label_export(
        scene_id: str, patch_id: str, body: LabelExportRequest
    ) -> dict[str, object]:
        """Start ``coperceive patches export`` for the patch, or a check that writes nothing.
        The answer comes at once with ``run`` running; ``GET`` says how it ended. 409 while
        another one runs, or when the patch changed after it was read."""
        scene = scene_of(scene_id)

        def start() -> dict[str, object]:
            dataset_of(scene)
            raw, out = _folder(body.raw, "raw dataset folder"), _folder(body.out, "new folder")
            # The manifest's digest and the exported patch are of the same bytes.
            data = read_patch_file(root, scene_id, patch_id)[0].read_bytes()
            patch, digest = load_patch(json.loads(data)), hashlib.sha256(data).hexdigest()
            entries = len(patch.history)
            if entries != body.expected_entries:
                raise PatchConflict(
                    f"patch {patch_id} changed after it was read: its log has "
                    f"{counted(entries, 'entry', 'entries')}, not {body.expected_entries}. "
                    "Nothing was exported: close the patch, open it again and look at the "
                    "change before you export."
                )
            folder = root / scene_id

            def work() -> LabelExport:
                if not body.write:
                    return check_labels(
                        folder, patch, raw, out, patch_sha256=digest, params=body.params
                    )
                return export_labels(
                    folder,
                    patch,
                    raw,
                    out,
                    patch_sha256=digest,
                    params=body.params,
                    leave_out=body.leave_out,
                )

            run = LabelExportRun(
                state="running",
                write=body.write,
                scene_id=scene_id,
                patch_id=patch_id,
                entries=entries,
                raw=body.raw,
                out=body.out,
                params=body.params,
                folder=str(out),
                outcome=None,
                problem=None,
            )
            runs.start(run, work)
            return view(scene, patch_id)

        return call(start)
