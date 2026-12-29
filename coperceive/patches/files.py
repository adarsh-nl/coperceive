# SPDX-License-Identifier: Apache-2.0
"""Patch files on disk: where a patch is kept, starting one, and a patched copy of a scene.

A patch of scene ``S`` is kept in ``<scenes>/annotation-patches/S/<patch_id>.json``, or in
``<patches>/S/<patch_id>.json`` when the caller names another folder (a scenes folder that
is read-only, or a cache that mirrors a cluster's scenes, where a patch would be lost with
the cache). A patch file is created exclusively and never overwritten. A patched copy is a
new prepared scene, written with :func:`coperceive.store.write_scene` into a new or empty
folder. Neither is ever placed in a prepared scene's folder or in the raw dataset that a
scene's ``raw`` link leads to, however the path is written. The scene that was read is
never changed.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO, cast

from coperceive.adapters.scene_paths import ScenePathError, reserved_on_windows, scene_path
from coperceive.camera_images import RAW_LINK
from coperceive.errors import CoperceiveError
from coperceive.model import SCHEMA_VERSION, Scene
from coperceive.patches.apply import PatchedScene, apply_patch
from coperceive.patches.format import (
    PATCHES_DIR,
    Patch,
    PatchError,
    annotations_fingerprint,
    check_patch,
    counted,
    load_patch,
    new_patch,
    patch_id_problem,
    read_document,
    scene_id_problem,
)
from coperceive.seen_by import adapter_name
from coperceive.store import read_scene, write_scene

#: The ``generator`` that the ``COMPLETE.json`` of a patched copy records.
COPY_GENERATOR = "coperceive patches apply"
#: The file a copy claims its folder with; it becomes ``COMPLETE.json`` when the copy is whole.
_CLAIM = ".COMPLETE.json.tmp"
_ELSEWHERE = "keep the patches in a folder of your own (`--patches DIR` on the command line)"
#: Appended to a patch file's name while one writer changes it (see :func:`append_entry`).
WRITING_SUFFIX = ".writing"
#: The first letter of the id that :func:`append_entry` gives each kind of entry.
_ID_PREFIX = {"edit": "e", "review": "m", "undo": "u", "redo": "r"}
#: In this process, one change of a patch file at a time and no read during a change (on
#: Windows a file that is open for reading cannot be replaced). Re-entrant, because a writer
#: reads the patch while it holds it. Other processes are kept out of a change by the
#: writer's file that :func:`create_patch` and :func:`append_entry` create exclusively.
_WRITES = threading.RLock()


class PatchConflict(PatchError):
    """The patch file exists already, changed since it was read, or is being changed by
    another writer. Reading it again and repeating the change is the remedy."""


class PatchMissing(PatchError):
    """No patch file of that id is kept for the scene."""


@dataclass(frozen=True)
class PatchListing:
    """One file in a scene's patch folder. ``problem`` says why it is not a usable patch of
    the scene; when it is None, ``patch`` is the checked patch."""

    patch_id: str
    patch: Patch | None
    problem: str | None


def patch_text(document: Mapping[str, object]) -> str:
    """The text of a patch file: the document as indented JSON in UTF-8, ending in a new line.
    Every patch file that Coperceive writes has this form."""
    return json.dumps(document, indent=2, ensure_ascii=False) + "\n"


def _identity(path: Path) -> tuple[int, int] | None:
    try:
        info = path.stat()
    except (OSError, ValueError):  # missing, unreadable, or behind a dangling link
        return None
    if info.st_ino == 0:  # no file id on this file system: only the paths can be compared
        return None
    return info.st_dev, info.st_ino


def _places(scenes: Path, scene_id: str) -> list[tuple[str, str, Path]]:
    """What a patch file or a copy stays out of, as ``(kind, what it is, path)``: the folder
    of scene ``scene_id`` (kind ``scene``), of every other prepared scene in ``scenes``
    (``other``), and the raw dataset that each one's ``raw`` link leads to (``raw``)."""
    folders = [("scene", scene_id, scenes / scene_id)]
    try:
        children = sorted(scenes.iterdir())
    except OSError:  # no scenes folder (yet): only the scene itself
        children = []
    for child in children:
        try:
            if child.name != scene_id and (child / "manifest.json").is_file():
                folders.append(("other", child.name, child))
        except OSError:  # a folder that cannot be read holds no scene that can be read
            continue
    places = [(kind, f"the folder of scene {name!r}", folder) for kind, name, folder in folders]
    for _kind, name, folder in folders:
        link = folder / RAW_LINK
        try:
            if link.is_symlink():
                what = f"the raw dataset that scene {name!r} links to ({link.resolve()})"
                places.append(("raw", what, link))
        except (OSError, RuntimeError):  # a loop of links leads nowhere that can be written
            continue
    return places


def _lies_in(path: Path, places: list[tuple[str, str, Path]]) -> tuple[str, str] | None:
    """The first of ``places`` that ``path`` is, lies inside or is reached through, as
    ``(kind, what it is)``.

    Compared as written, with every link followed, and by file identity: each existing
    folder on the way to ``path``, as written (``..`` taken after the links before it, as
    the system does) and with links followed, is compared with each place. So a path given
    through a link, through ``..`` or in other letter case on a file system that ignores
    case is found as well.
    """
    try:
        written, resolved = path.absolute(), path.resolve()
        lexical = Path(os.path.abspath(path))
        passed = {_identity(step) for step in (written, *written.parents)}
        passed |= {_identity(step) for step in (resolved, *resolved.parents)}
        passed.discard(None)
        for kind, what, place in places:
            pairs = [(lexical, Path(os.path.abspath(place))), (resolved, place.resolve())]
            if any(at == above or above in at.parents for at, above in pairs):
                return kind, what
            if _identity(place) in passed:
                return kind, what
    except (OSError, RuntimeError) as error:  # a loop of links
        raise PatchError(
            f"cannot follow the links in {path} ({error}). Choose a folder that is reached "
            "without a loop of links."
        ) from None
    return None


def patch_folder(scenes: Path, scene_id: str, *, patches: Path | None = None) -> Path:
    """The folder that the patches of scene ``scene_id`` are kept in. Nothing is created.

    Raises :class:`PatchError` for a scene id the checker refuses, for a scene that is
    itself named ``annotation-patches`` (in any letter case) when the patches are kept in
    the scenes folder, for a link in place of that ``annotation-patches`` folder or of the
    scene's folder in the patches folder, and for a place inside a prepared scene's folder,
    which preparing the scene again can delete, or inside the raw dataset.
    """
    problem = scene_id_problem(scene_id)
    if problem is not None:
        raise PatchError(
            f"scene id {scene_id!r} cannot be named in a patch: it {problem}. Patches can be "
            "kept only for a scene whose id the patch format accepts."
        )
    root = scenes / PATCHES_DIR if patches is None else patches
    if patches is None and scene_id.casefold() == PATCHES_DIR:
        case = ""
        if scene_id != PATCHES_DIR:
            case = " (letter case aside, which many file systems ignore)"
        raise PatchError(
            f"scene {scene_id!r} has the name of the folder that holds the patches of every "
            f"scene in {scenes}{case}, so its patches would lie inside its own folder: "
            f"{_ELSEWHERE}."
        )
    if patches is None and root.is_symlink():
        raise PatchError(
            f"{root} is a link. Patches are kept in a real folder inside {scenes}, never "
            f"through a link: replace the link with a folder, or {_ELSEWHERE}."
        )
    try:
        folder = scene_path(root, scene_id)
    except ScenePathError as error:
        raise PatchError(
            f"{error}. The patches of scene {scene_id!r} are kept in a real folder inside "
            f"{root}, never through a link: replace the link with a folder, or {_ELSEWHERE}."
        ) from None
    found = _lies_in(folder, _places(scenes, scene_id))
    if found is not None:
        kind, what = found
        reason = (
            "nothing is ever written into the raw dataset"
            if kind == "raw"
            else "preparing the scene again can delete that folder with its patches"
        )
        raise PatchError(
            f"{folder} is {what}, inside it or reached through it, and {reason}: "
            f"{_ELSEWHERE}, outside every scene and the raw dataset."
        )
    return folder


def patch_location(
    scenes: Path, scene_id: str, patch_id: str, *, patches: Path | None = None
) -> Path:
    """The file that patch ``patch_id`` of scene ``scene_id`` is kept in. Nothing is created.

    Raises :class:`PatchError` for a patch id the checker refuses or that no file can have
    on Windows, and for every place :func:`patch_folder` refuses.
    """
    problem = patch_id_problem(patch_id)
    if problem is None and reserved_on_windows(patch_id):
        problem = f"names a device on Windows, where no file can be called {patch_id}.json"
    if problem is not None and scene_id_problem(scene_id) is None:  # the scene id goes first
        raise PatchError(f"{patch_id!r} cannot be a patch id: it {problem}. Choose another id.")
    return patch_folder(scenes, scene_id, patches=patches) / f"{patch_id}.json"


def create_patch(scenes: Path, scene: Scene, patch_id: str, *, patches: Path | None = None) -> Path:
    """Write a new, empty patch of ``scene`` as it is now, and return its path.

    The place is :func:`patch_location`'s. A patch that already exists is never
    overwritten, and :class:`PatchConflict` says so.

    The writer's file ``<patch id>.json.writing`` is taken exclusively first, as
    :func:`append_entry` takes it, so an append in that moment is told that a writer is at
    work. The text is written into it and flushed to disk, and the file is then linked to
    the patch's name, which fails when a file of that name exists: a reader finds no patch
    or the whole new one. Where the file system has no hard links, the text is written into
    a file created exclusively under the patch's name while the writer's file is held.
    """
    path = patch_location(scenes, scene.scene_id, patch_id, patches=patches)
    text = patch_text(new_patch(scene, patch_id))
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise PatchError(
            f"cannot create the folder {path.parent} ({error}). Where the scenes folder is "
            f"read-only or is a cache of a cluster's scenes, {_ELSEWHERE}."
        ) from None
    with _WRITES:
        if os.path.lexists(path):
            raise _exists(path, scene.scene_id, patch_id)
        temporary, handle = _take(path, scene.scene_id, patch_id, starting=True)
        try:
            with handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            _publish(temporary, path, text, scene.scene_id, patch_id)
        except OSError as error:
            raise PatchError(
                f"cannot write {path} ({error}). Nothing was kept; try again."
            ) from None
        finally:
            temporary.unlink(missing_ok=True)  # the file this call created
    return path


def _exists(path: Path, scene_id: str, patch_id: str) -> PatchConflict:
    return PatchConflict(
        f"patch {patch_id} of scene {scene_id!r} already exists: {path}. A patch file is never "
        "overwritten: choose another patch id, or add entries to that patch."
    )


def _publish(temporary: Path, path: Path, text: str, scene_id: str, patch_id: str) -> None:
    """Give the whole file ``temporary`` the name ``path`` as well, never over a file."""
    try:
        os.link(temporary, path)
        return
    except FileExistsError:
        raise _exists(path, scene_id, patch_id) from None
    except OSError:  # no hard links here (FAT and some network shares): write in place
        pass
    try:
        handle = path.open("x", encoding="utf-8")
    except FileExistsError:
        raise _exists(path, scene_id, patch_id) from None
    try:
        with handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
    except OSError:
        path.unlink(missing_ok=True)  # the file this call created, never an older one
        raise


def read_patch_file(
    scenes: Path, scene_id: str, patch_id: str, *, patches: Path | None = None
) -> tuple[Path, dict[str, object], Patch]:
    """The file of patch ``patch_id`` of scene ``scene_id``, its document and the checked
    patch. The file is only read, never while this process changes a patch file.

    Raises :class:`PatchMissing` when there is no such file, and :class:`PatchError` for
    every place :func:`patch_location` refuses, a link in place of the file, a file that is
    not a usable patch, and a patch that records another scene or another patch id.
    """
    path = patch_location(scenes, scene_id, patch_id, patches=patches)
    with _WRITES:
        if path.is_symlink():
            raise PatchError(
                f"{path} is a link. A patch is read and written only as a real file in the "
                "patch folder of its scene: put the file itself there in place of the link."
            )
        if not path.is_file():
            raise PatchMissing(
                f"scene {scene_id!r} has no patch {patch_id}: {path} does not exist. Start the "
                "patch first, or choose one of the patches the scene has."
            )
        document = read_document(path)
    patch = load_patch(document)
    if patch.scene_id != scene_id or patch.patch_id != patch_id:
        raise PatchError(
            f"{path} records patch {patch.patch_id} of scene {patch.scene_id!r}, so it is not "
            f"patch {patch_id} of scene {scene_id!r}. A patch file is named after its patch "
            "id and kept in the folder of its scene: rename or move the file."
        )
    return path, cast(dict[str, object], document), patch


def list_patches(scenes: Path, scene_id: str, *, patches: Path | None = None) -> list[PatchListing]:
    """Every ``<patch id>.json`` in the patch folder of scene ``scene_id``, in the order of
    the ids, each read with :func:`read_patch_file`. A file that is not a usable patch of
    the scene, a link among them, is listed with its problem. A missing folder lists none;
    files whose name no patch id gives, such as a writer's ``.writing`` file, are left out.
    """
    folder = patch_folder(scenes, scene_id, patches=patches)
    try:
        # By id, not by file name: id "a" comes before "a-b", though "a-b.json" < "a.json".
        names = sorted((entry.name for entry in folder.iterdir()), key=_by_id)
    except FileNotFoundError:
        return []
    except OSError as error:
        raise PatchError(
            f"cannot list {folder} ({error}). Check that the folder can be read."
        ) from None
    listings: list[PatchListing] = []
    for name in names:
        patch_id = name.removesuffix(".json")
        if patch_id == name or patch_id_problem(patch_id) is not None:
            continue
        try:
            patch = read_patch_file(scenes, scene_id, patch_id, patches=patches)[2]
        except PatchMissing:  # a folder named like a patch, or a file removed meanwhile
            continue
        except PatchError as error:
            listings.append(PatchListing(patch_id, None, str(error)))
            continue
        listings.append(PatchListing(patch_id, patch, None))
    return listings


def _by_id(name: str) -> tuple[str, str]:
    return name.removesuffix(".json"), name


def check_unchanged(patch_id: str, entries: int, expected_entries: int) -> None:
    """Raise :class:`PatchConflict` when a patch's log has another number of entries than
    the one a change was made for."""
    if entries != expected_entries:
        raise PatchConflict(
            f"patch {patch_id} changed after it was read: its log has "
            f"{counted(entries, 'entry', 'entries')}, and this change was made "
            f"for a log of {expected_entries}. Nothing was written: read the patch "
            "again and repeat the change."
        )


def append_entry(
    scenes: Path,
    scene: Scene,
    patch_id: str,
    entry: Mapping[str, object],
    *,
    expected_entries: int,
    patches: Path | None = None,
) -> tuple[dict[str, object], Patch]:
    """Append one entry to the log of patch ``patch_id`` of ``scene``; return the new
    document and the checked patch.

    ``entry`` is an edit, a ``review``, an ``undo`` or a ``redo`` without an ``id``. Its id is
    ``e<n>``, ``m<n>``, ``u<n>`` or ``r<n>``, ``n`` being its place in the log counted from 1
    (the next free number when a hand-written entry took that id). The file changes only when
    its log still has ``expected_entries`` entries, the new document passes the checker and
    the patch with the new entry applies to ``scene``; otherwise nothing is written, and
    :class:`PatchConflict` or :class:`PatchError` says why.

    One writer at a time: ``<patch id>.json.writing`` is created exclusively beside the
    patch before the file is read, takes the new text and is renamed over the file, so a
    reader always finds the whole old file or the whole new one. When that file exists,
    another writer is at work, or one stopped part way and left it: the message says so.
    """
    return _append(scenes, scene, patch_id, [entry], expected_entries, patches)


def append_step(
    scenes: Path,
    scene: Scene,
    patch_id: str,
    edits: Sequence[Mapping[str, object]],
    *,
    expected_entries: int,
    patches: Path | None = None,
) -> tuple[dict[str, object], Patch]:
    """Append ``edits`` as one step of undo, with the rules of :func:`append_entry`: all of
    them in one write, or none. Two or more edits get the same ``group``, the id of the
    first; a single edit is a step without one."""
    if not edits or any(edit.get("entry") != "edit" or "group" in edit for edit in edits):
        raise PatchError("a step to append is one or more edits, each without a group.")
    return _append(scenes, scene, patch_id, edits, expected_entries, patches)


def _append(
    scenes: Path,
    scene: Scene,
    patch_id: str,
    entries: Sequence[Mapping[str, object]],
    expected_entries: int,
    patches: Path | None,
) -> tuple[dict[str, object], Patch]:
    for entry in entries:
        kind = entry.get("entry")
        if "id" in entry or not isinstance(kind, str) or kind not in _ID_PREFIX:
            raise PatchError(
                "an entry to append is an edit, a review, an undo or a redo without an id: the "
                "id is given when it is appended."
            )
    path = patch_location(scenes, scene.scene_id, patch_id, patches=patches)
    with _WRITES:
        temporary, handle = _take(path, scene.scene_id, patch_id)
        try:
            with handle:
                document = read_patch_file(scenes, scene.scene_id, patch_id, patches=patches)[1]
                log = cast(list[object], document["log"])
                check_unchanged(patch_id, len(log), expected_entries)
                taken = {cast(dict[str, object], item)["id"] for item in log}
                number = len(log)
                added: list[dict[str, object]] = []
                for entry in entries:
                    prefix = _ID_PREFIX[cast(str, entry["entry"])]
                    number += 1
                    while f"{prefix}{number}" in taken:
                        number += 1
                    added.append({"id": f"{prefix}{number}", **entry})
                if len(added) > 1:
                    added = [{**entry, "group": added[0]["id"]} for entry in added]
                changed = {**document, "log": [*log, *added]}
                problems = check_patch(changed)
                if problems:
                    raise PatchError(_refused(patch_id, len(log), len(added), problems))
                patch = load_patch(changed)
                try:
                    apply_patch(scene, patch)
                except PatchError as error:
                    raise PatchError(f"{error} Nothing was added to patch {patch_id}.") from None
                handle.write(patch_text(changed))
                handle.flush()
                os.fsync(handle.fileno())
            try:
                os.replace(temporary, path)
            except PermissionError:  # on Windows: another program has the patch file open
                raise PatchConflict(
                    f"cannot replace {path} with the new text: another program has the file "
                    "open, or the folder does not allow it. Nothing was written: try again in a "
                    "moment, and if it keeps failing, close the file in other programs and check "
                    "that the folder can be written to."
                ) from None
        except OSError as error:
            temporary.unlink(missing_ok=True)  # the file this call created
            raise PatchError(
                f"cannot write {path} ({error}). The patch is as it was: try again."
            ) from None
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
    return changed, patch


def _take(
    path: Path, scene_id: str, patch_id: str, *, starting: bool = False
) -> tuple[Path, TextIO]:
    """Create the writer's file beside ``path`` exclusively and return it open. A link of
    that name is never followed: it is an existing file, so another writer's."""
    temporary = path.with_name(path.name + WRITING_SUFFIX)
    try:
        return temporary, temporary.open("x", encoding="utf-8")
    except FileExistsError:
        raise PatchConflict(
            f"patch {patch_id} is being changed by another writer: {temporary} exists. Try "
            "again in a moment. If no other Coperceive is changing this patch, that file was "
            "left by one that stopped part way: delete it and try again."
        ) from None
    except OSError as error:
        if isinstance(error, FileNotFoundError) and not starting:
            raise PatchMissing(
                f"scene {scene_id!r} has no patch {patch_id}: {path} does not exist. Start the "
                "patch first, or choose one of the patches the scene has."
            ) from None
        elsewhere = f", or {_ELSEWHERE}" if starting else ""
        raise PatchError(
            f"cannot create {temporary} ({error}). Check that the patch folder can be written "
            f"to{elsewhere}."
        ) from None


def _refused(patch_id: str, index: int, count: int, problems: list[str]) -> str:
    """The checker's problems with appended entries, named without their place in the log
    (of several entries, by their place in the step)."""
    named: list[str] = []
    for problem in problems:
        for offset in range(count):
            here = f"$.log[{index + offset}]"
            which = f"edit {offset + 1} of {count}: " if count > 1 else ""
            if problem.startswith(f"{here}."):
                named.append(which + problem[len(here) + 1 :])
                break
            if problem.startswith(here):
                named.append(f"{which}the entry{problem[len(here) :]}")
                break
        else:
            named.append(problem)
    what = "the entry was" if count == 1 else f"the {count} edits were"
    return f"{what} not added to patch {patch_id}: {'; '.join(named)}. Nothing was written."


def _filled(out: Path, *, but: str | None = None) -> bool:
    try:
        return any(entry.name != but for entry in out.iterdir())
    except OSError as error:
        raise PatchError(f"cannot list {out} ({error}). Choose a new or empty folder.") from None


def check_new_folder(scene_folder: Path, raw_root: Path, out: Path) -> None:
    """Refuse ``out`` unless nothing exists there, not even a link, and it lies outside
    ``raw_root`` and every place a patched copy of the scene stays out of."""
    raw = ("raw", f"the raw dataset {raw_root}", raw_root)
    _check_place(scene_folder, out, "Exported labels are", raw)
    if os.path.lexists(out):
        raise PatchError(
            f"{out} exists. Labels are exported only into a folder that does not exist yet, so "
            "that nothing is overwritten or mixed with them: choose another name."
        )


def _check_out(scene_folder: Path, out: Path) -> None:
    _check_place(scene_folder, out, "A patched copy is")
    if not out.exists() and not out.is_symlink():
        return
    if not out.is_dir():
        raise PatchError(f"{out} exists and is not a folder. Choose a new or empty folder.")
    if _filled(out):
        raise PatchError(
            f"{out} is not empty. A patched copy is written only into a new or empty folder, "
            "so that nothing is overwritten or mixed with it: choose another folder, or empty "
            "this one."
        )


def _check_place(scene_folder: Path, out: Path, result: str, *more: tuple[str, str, Path]) -> None:
    scenes = scene_folder.parent
    places = [*more, *_places(scenes, scene_folder.name)]
    patches = scenes / PATCHES_DIR
    places.append(("patches", f"the folder of the patches of every scene in {scenes}", patches))
    found = _lies_in(out, places)
    if found is not None:
        kind, what = found
        why = {
            "scene": "the scene it is made from: choose a new folder outside it",
            "other": "a prepared scene: choose a new folder outside every scene",
            "raw": "the raw dataset: choose a new folder outside it",
            "patches": "the patches folder: choose a new folder outside it",
        }[kind]
        raise PatchError(
            f"{out} is {what}, inside it or reached through it. {result} never written into {why}."
        )


def _claim(out: Path) -> Path:
    """Take ``out`` for one copy: the claim file is created exclusively, and the folder must
    hold nothing else, so two commands never mix their files in one folder."""
    claim = out / _CLAIM
    taken = (
        f"{out} is not empty any more: something else wrote into it while the scene was read. "
        "Nothing was written into it; choose another folder."
    )
    try:
        out.mkdir(parents=True, exist_ok=True)
        claim.open("x", encoding="utf-8").close()
    except FileExistsError:
        raise PatchError(taken) from None
    except OSError as error:
        raise PatchError(
            f"cannot create {claim} ({error}). Choose a folder that can be written to."
        ) from None
    if _filled(out, but=_CLAIM):
        claim.unlink(missing_ok=True)  # the file this call created
        raise PatchError(taken)
    return claim


def write_patched_copy(scene_folder: Path, patch: Patch, out: Path) -> PatchedScene:
    """Apply ``patch`` to the prepared scene in ``scene_folder`` and write the result into
    ``out`` as a new prepared scene; return the patched scene.

    ``out`` is a new or empty folder outside every prepared scene of the scenes folder, its
    ``annotation-patches`` folder and the raw dataset their ``raw`` links lead to, also when
    a link, ``..`` or other letter case leads there. The copy holds the scene's tables with
    the patched boxes, its points, and a ``COMPLETE.json`` that names the patch and both
    annotation fingerprints, renamed into place last so that it is whole or absent. Image
    paths are written as recorded. Nothing in ``scene_folder`` changes, and a patch that
    cannot be applied writes nothing.
    """
    _check_out(scene_folder, out)
    scene = read_scene(scene_folder)
    patched = apply_patch(scene, patch)
    marker: dict[str, object] = {
        "scene_id": scene.scene_id,
        "schema_version": SCHEMA_VERSION,
        "generator": COPY_GENERATOR,
        "patch": {
            "patch_id": patch.patch_id,
            "scene_annotations_sha256": patch.annotations_sha256,
            "annotations_sha256": annotations_fingerprint(patched.scene.annotations),
        },
    }
    adapter = adapter_name(scene_folder)
    if adapter is not None:  # kept, so that what depends on the dataset reads the copy alike
        marker["adapter"] = adapter
    text = json.dumps(marker, indent=2, ensure_ascii=False) + "\n"
    claim = _claim(out)  # after reading: the scene may take a while to read
    try:
        write_scene(patched.scene, out)
        claim.write_text(text, encoding="utf-8")
        os.replace(claim, out / "COMPLETE.json")
    except (OSError, ValueError, CoperceiveError) as error:
        raise PatchError(
            f"cannot write the copy into {out} ({error}). What was written there is "
            "incomplete (it has no COMPLETE.json): delete it and try again."
        ) from None
    return patched
