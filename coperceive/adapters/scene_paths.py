# SPDX-License-Identifier: Apache-2.0
"""Scene ids are one safe path part, and their paths stay inside a library root."""

from __future__ import annotations

import re
import shutil
from contextlib import suppress
from pathlib import Path

from coperceive.errors import CoperceiveError

WINDOWS_RESERVED = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)
_SAFE = re.compile(r"^[^/\\:\x00-\x1f]+$")


def reserved_on_windows(name: str) -> bool:
    """``name`` is a device name on Windows (``CON``, ``nul.txt``): no file can have it."""
    return name.split(".", 1)[0].upper() in WINDOWS_RESERVED


class ScenePathError(CoperceiveError):
    """A scene id or its resolved path would leave the library root."""


def safe_scene_id(value: object) -> str:
    """A scene id that is exactly one path component on every supported OS."""
    if not isinstance(value, str) or not value:
        raise ScenePathError("unsafe scene id: empty")
    if value in {".", ".."}:
        raise ScenePathError(f"unsafe scene id: {value!r}")
    if not _SAFE.fullmatch(value):
        raise ScenePathError(f"unsafe scene id: {value!r} contains a path separator or NUL")
    if value != value.strip() or value.endswith("."):
        raise ScenePathError(f"unsafe scene id: {value!r} has a trailing dot or space")
    if reserved_on_windows(value):
        raise ScenePathError(f"unsafe scene id: {value!r} is a reserved Windows name")
    return value


def scene_path(root: Path, scene_id: str) -> Path:
    """``root / safe_scene_id(scene_id)`` with a resolved containment check.

    A pre-existing symlink at the destination is refused: a scene directory is a
    real directory under the library root, never a link to somewhere else.
    """
    safe = safe_scene_id(scene_id)
    root_resolved = root.resolve()
    candidate = root / safe
    try:
        if candidate.is_symlink():
            raise ScenePathError(f"unsafe scene path: {scene_id!r} is a symlink")
        parent = candidate.parent.resolve()
    except OSError as exc:
        raise ScenePathError(f"unsafe scene path for {scene_id!r}: {exc}") from None
    if parent != root_resolved and root_resolved not in parent.parents:
        raise ScenePathError(f"unsafe scene path for {scene_id!r}: outside {root_resolved}")
    return candidate


def remove_scene_tree(path: Path, root: Path, scene_id: str) -> None:
    """Delete a scene directory only after proving it is a real child of ``root``."""
    target = scene_path(root, scene_id)
    if target.is_symlink():
        raise ScenePathError(f"unsafe scene path: {scene_id!r} is a symlink")
    if path != target:
        raise ScenePathError(f"unsafe scene path for {scene_id!r}")
    if path.exists():
        shutil.rmtree(path)


def _set_aside_path(root: Path, scene_id: str) -> Path:
    """Where the old scene waits while a new one takes its name; no scene list shows it."""
    return scene_path(root, f".old-{safe_scene_id(scene_id)}")


def _remove_set_aside(aside: Path) -> None:
    # The marker goes first, so that a half-removed copy never counts as a complete scene.
    with suppress(OSError):
        (aside / "COMPLETE.json").unlink()
    shutil.rmtree(aside, ignore_errors=True)


def remove_set_aside(root: Path, scene_id: str) -> None:
    """Remove the old copy a kill inside :func:`replace_scene` left, as far as possible.

    Only for a scene known to be complete at its name: the copy may be the only one.
    """
    _remove_set_aside(_set_aside_path(root, scene_id))


def restore_set_aside(root: Path, scene_id: str) -> None:
    """Give a complete old scene its name back after a kill inside :func:`replace_scene`.

    Call it at the start of a preparation: a build that then fails leaves the old scene.
    """
    final = scene_path(root, scene_id)
    aside = _set_aside_path(root, scene_id)
    if final.exists():
        return
    if all((aside / name).is_file() for name in ("manifest.json", "COMPLETE.json")):
        aside.rename(final)


def replace_scene(new: Path, root: Path, scene_id: str) -> None:
    """Put the complete scene ``new`` at ``root / scene_id``, in place of an old one if any.

    The old scene is set aside and removed only once the new one has its name. When the
    new one cannot be renamed, the old one gets its name back and the error is raised. An
    old scene that cannot be removed stays set aside; the new one is in place all the same,
    but the next replacement is refused until that copy is gone.
    """
    final = scene_path(root, scene_id)
    aside = _set_aside_path(root, scene_id)
    replaces = final.is_dir()
    if replaces:
        _remove_set_aside(aside)
        if aside.exists():
            raise ScenePathError(
                f"the earlier copy of this scene in {aside} could not be removed, so the new one "
                "was not put in place; the scene is unchanged. Close what still uses that folder, "
                "delete it, and prepare the scene again"
            )
        final.rename(aside)
    try:
        new.rename(final)
    except BaseException:
        if replaces:
            with suppress(OSError):  # the first error is the one to report
                aside.rename(final)
        raise
    _remove_set_aside(aside)
