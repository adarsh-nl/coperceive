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
from pathlib import Path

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
    new_patch,
    patch_id_problem,
    scene_id_problem,
)
from coperceive.seen_by import adapter_name
from coperceive.store import read_scene, write_scene

#: The ``generator`` that the ``COMPLETE.json`` of a patched copy records.
COPY_GENERATOR = "coperceive patches apply"
#: The file a copy claims its folder with; it becomes ``COMPLETE.json`` when the copy is whole.
_CLAIM = ".COMPLETE.json.tmp"
_ELSEWHERE = "keep the patches in a folder of your own (`--patches DIR` on the command line)"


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


def patch_location(
    scenes: Path, scene_id: str, patch_id: str, *, patches: Path | None = None
) -> Path:
    """The file that patch ``patch_id`` of scene ``scene_id`` is kept in. Nothing is created.

    Raises :class:`PatchError` for an id the checker refuses or that no file can have on
    Windows, for a scene that is itself named ``annotation-patches`` (in any letter case)
    when the patches are kept in the scenes folder, for a link in place of that
    ``annotation-patches`` folder or of the scene's folder in the patches folder, and for a
    place inside a prepared scene's folder, which preparing the scene again can delete, or
    inside the raw dataset.
    """
    problem = scene_id_problem(scene_id)
    if problem is not None:
        raise PatchError(
            f"scene id {scene_id!r} cannot be named in a patch: it {problem}. Patches can be "
            "kept only for a scene whose id the patch format accepts."
        )
    problem = patch_id_problem(patch_id)
    if problem is None and reserved_on_windows(patch_id):
        problem = f"names a device on Windows, where no file can be called {patch_id}.json"
    if problem is not None:
        raise PatchError(f"{patch_id!r} cannot be a patch id: it {problem}. Choose another id.")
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
    return folder / f"{patch_id}.json"


def create_patch(scenes: Path, scene: Scene, patch_id: str, *, patches: Path | None = None) -> Path:
    """Write a new, empty patch of ``scene`` as it is now, and return its path.

    The place is :func:`patch_location`'s. The file is created exclusively: a patch that
    already exists is never overwritten, and :class:`PatchError` says so.
    """
    path = patch_location(scenes, scene.scene_id, patch_id, patches=patches)
    text = json.dumps(new_patch(scene, patch_id), indent=2, ensure_ascii=False) + "\n"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise PatchError(
            f"cannot create the folder {path.parent} ({error}). Where the scenes folder is "
            f"read-only or is a cache of a cluster's scenes, {_ELSEWHERE}."
        ) from None
    try:
        handle = path.open("x", encoding="utf-8")
    except FileExistsError:
        raise PatchError(
            f"patch {patch_id} of scene {scene.scene_id!r} already exists: {path}. A patch "
            "file is never overwritten: choose another patch id, or add entries to that patch."
        ) from None
    except OSError as error:
        raise PatchError(
            f"cannot create {path} ({error}). Check that the folder can be written to, or "
            f"{_ELSEWHERE}."
        ) from None
    try:
        with handle:
            handle.write(text)
    except OSError as error:
        path.unlink(missing_ok=True)  # the file this call created, never an older one
        raise PatchError(f"cannot write {path} ({error}). Nothing was kept; try again.") from None
    return path


def _filled(out: Path, *, but: str | None = None) -> bool:
    try:
        return any(entry.name != but for entry in out.iterdir())
    except OSError as error:
        raise PatchError(f"cannot list {out} ({error}). Choose a new or empty folder.") from None


def _check_out(scene_folder: Path, out: Path) -> None:
    scenes = scene_folder.parent
    places = _places(scenes, scene_folder.name)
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
            f"{out} is {what}, inside it or reached through it. A patched copy is never "
            f"written into {why}."
        )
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
