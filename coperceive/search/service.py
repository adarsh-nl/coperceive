# SPDX-License-Identifier: Apache-2.0
"""Scene search for the app: one JSON answer for each thing the Library's search box asks.

The box asks three things: the state of the scene index, one step of building it, and a
search. :func:`answer` answers each with one document. The local server returns it from
its ``/api/scene-search`` routes and ``coperceive scenes app`` prints it, so a page served
by ``coperceive serve`` and the desktop app, which runs the command, show the same thing.
The ``result`` of a search is the document ``coperceive scenes search --json`` prints.
Both go through the same three functions: :func:`load_checked` loads the index and compares
it with the scene folders, :func:`search_loaded` answers the query from it and
:func:`search_document` builds the document; :func:`note_lines` words the "no value" lines
of both. They differ only in what happens around those: the command raises a missing or
damaged index as an error, the app's answer reports it as the state of the index.

Only a ``build`` request writes, and only the folder's own index file,
``ROOT/.coperceive-index/scenes.json``. A search never builds or updates the index.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from coperceive.search.evaluate import SearchResult, search
from coperceive.search.index import (
    INDEX_DIR,
    INDEX_FILE,
    MANIFEST,
    IndexNotWritable,
    SceneFacts,
    SceneIndexError,
    build_index,
    check_index,
    default_index_path,
    load_index,
    scene_folders,
)
from coperceive.search.language import QueryError, parse, printable

REQUESTS = ("state", "build", "search")
# One build request reads scenes for about this long, writes the index and answers. The
# app asks again while the answer says there is more, so no request runs without an end.
# The time counts from the start of the reading; a step stops only after one indexed scene.
BUILD_SECONDS = 10.0

Stale = dict[str, list[str]]
Scenes = tuple[SceneFacts, ...]

_ONE_SCENE = (
    "This folder is one scene, so it has no scene index: the index is never written inside "
    "a scene folder. Open the folder that holds your scene folders to search them."
)
_CHECK_FOLDER = "Check that you may read and write the folder, then try again."
_NOT_WRITABLE = (
    "The scene index cannot be written to {where} in this folder ({reason}). Check that "
    "you may write to the folder. From a terminal you can keep the index somewhere else "
    "with `coperceive scenes index ROOT --index PATH` and search it with "
    "`coperceive scenes search ROOT QUERY --index PATH`."
)


def load_checked(
    root: Path,
    index_path: Path | None = None,
    *,
    check: bool = True,
    folders: Sequence[tuple[str, Path]] | None = None,
) -> tuple[Scenes, Stale | None]:
    """The index of ``root`` and, with ``check``, how it differs from the scene folders.

    The one place where the command and the app's answer load the index. ``folders`` is
    the result of ``scene_folders(root)`` when the caller has it already. A missing or
    damaged index raises ``SceneIndexError``; the folders may raise it or ``OSError``.
    """
    scenes = load_index(default_index_path(root) if index_path is None else index_path)
    return scenes, (check_index(root, scenes, folders) if check else None)


def search_loaded(
    scenes: Scenes, stale: Stale | None, query: str
) -> tuple[SearchResult, Stale | None]:
    """``query`` answered from what :func:`load_checked` returned: the one place where the
    command and the app's answer search. A mistake in the query raises ``QueryError``."""
    return search(scenes, query), stale


def run_search(
    root: Path, query: str, index_path: Path | None = None, *, check: bool = True
) -> tuple[SearchResult, Stale | None]:
    """Answer ``query`` from the index of ``root``, as ``coperceive scenes search`` does.

    With ``check`` the index is also compared with the scene folders. A mistake in the
    query is a ``QueryError`` before any index problem; the index and the folders raise
    ``SceneIndexError`` or ``OSError``.
    """
    parse(query)
    return search_loaded(*load_checked(root, index_path, check=check), query)


def search_document(result: SearchResult, stale: Stale | None) -> dict[str, object]:
    """What ``coperceive scenes search --json`` prints, and the ``result`` of a search answer.

    ``index_check`` is null when the index was not compared with the scene folders.
    """
    return {**result.to_json(), "index_check": stale}


def note_lines(result: SearchResult) -> list[str]:
    """The "no value", "no weather stored" and "unknown class" lines of a result, as the
    command prints them.

    Names are made printable, so a line never sends a control sequence to a terminal.
    """
    total = result.scenes_searched
    note = "(not recorded, or nothing to measure)"
    lines = [
        f"no value: {printable(name)} in {count} of {total} scenes {note}"
        for name, count in result.no_value.items()
    ]
    lines += [
        f"no weather stored: {name} in {count} of {total} scenes (probably prepared by an "
        "earlier version; prepare them again from the same raw files, then update the index)"
        for name, count in result.without_weather.items()
    ]
    lines += [
        f'unknown class: "{printable(name)}" is in no indexed scene'
        for name in result.unknown_classes
    ]
    return lines


def answer(root: Path, request: str, query: str = "") -> dict[str, object]:
    """The app's answer to one request about the scenes under ``root``.

    ``index`` is always there: the state of the index after the request (``missing``,
    ``current``, ``out_of_date``, ``unreadable``, or ``unavailable`` with a ``detail``
    that says why and what to do) and its counts. ``build`` reports one step of a build
    and whether there is ``more`` to do. ``result`` is the search result, ``notes`` its
    "no value" lines, and ``error`` a mistake in the query with its position.
    """
    if request not in REQUESTS:
        raise ValueError(f"request must be one of {', '.join(REQUESTS)}, not {request!r}")
    body: dict[str, object] = {"build": None, "result": None, "notes": [], "error": None}
    if request == "build":
        index, body["build"] = _build_step(root)
        return {"index": index, **body}
    index, scenes, stale = _index_state(root)
    if request == "search":
        try:
            # A mistake in the query is reported whatever the state of the index is.
            parse(query)
            found = None if scenes is None else search_loaded(scenes, stale, query)
        except QueryError as exc:
            body["error"] = {
                "code": exc.code,
                "message": str(exc),
                "position": exc.position,
                "pointer": exc.pointer(),
            }
        else:
            if found is not None:
                body["result"] = search_document(*found)
                body["notes"] = note_lines(found[0])
    return {"index": index, **body}


def _build_step(root: Path) -> tuple[dict[str, object], dict[str, object] | None]:
    """One step of a build: the state of the index after it, and the report of the step
    (None when nothing could be built; the state then says why in ``detail``).

    The folder is listed twice, by the build and for the state after it; the state before
    is not asked for, only whether the folder is one scene.
    """
    try:
        one_scene = (root / MANIFEST).is_file()
    except OSError:
        one_scene = False  # the build says what is wrong with the folder
    if one_scene:
        return _state("unavailable", found=1, detail=_ONE_SCENE), None
    try:
        report = build_index(root, budget_s=BUILD_SECONDS)
    except SceneIndexError as exc:
        detail = str(exc)
        if isinstance(exc, IndexNotWritable):
            where = f"{INDEX_DIR}/{INDEX_FILE}"
            detail = _NOT_WRITABLE.format(where=where, reason=exc.reason)
    except OSError as exc:
        detail = f"The scene index could not be built ({exc}). {_CHECK_FOLDER}"
    else:
        index = _index_state(root)[0]
        failed = [{"path": path, "reason": printable(why)} for path, why in report.failed]
        unread = _count(index, "changed") + _count(index, "new") - len(failed)
        return index, {
            "indexed": len(report.indexed),
            "reused": len(report.reused),
            "removed": len(report.removed),
            "failed": failed,
            "more": index["state"] == "out_of_date" and unread > 0,
        }
    return {**_index_state(root)[0], "state": "unavailable", "detail": printable(detail)}, None


def _count(index: dict[str, object], key: str) -> int:
    value = index[key]
    return value if isinstance(value, int) else 0


def _state(
    state: str,
    *,
    found: int = 0,
    indexed: int = 0,
    stale: Stale | None = None,
    detail: str | None = None,
) -> dict[str, object]:
    counts = {"changed": 0, "new": found, "removed": 0}
    if stale is not None:
        counts = {key: len(stale[key]) for key in counts}
    return {
        "state": state,
        "scenes_found": found,
        "scenes_indexed": indexed,
        **counts,
        "detail": detail,
    }


def _index_state(root: Path) -> tuple[dict[str, object], Scenes | None, Stale | None]:
    """The state of the index of ``root``; its scenes and its check when it can be searched."""
    try:
        folders = scene_folders(root)
        if [path for path, _folder in folders] == ["."]:
            return _state("unavailable", found=1, detail=_ONE_SCENE), None, None
        if not default_index_path(root).is_file():
            return _state("missing", found=len(folders)), None, None
        try:
            scenes, stale = load_checked(root, folders=folders)
        except SceneIndexError:
            # Damaged, or written by another version: a build replaces it.
            return _state("unreadable", found=len(folders)), None, None
    except SceneIndexError as exc:
        return _state("unavailable", detail=printable(str(exc))), None, None
    except OSError as exc:
        detail = f"The scene index of this folder cannot be read ({exc}). {_CHECK_FOLDER}"
        return _state("unavailable", detail=printable(detail)), None, None
    state = "out_of_date" if stale is not None and any(stale.values()) else "current"
    return _state(state, found=len(folders), indexed=len(scenes), stale=stale), scenes, stale
