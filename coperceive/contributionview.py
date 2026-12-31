# SPDX-License-Identifier: Apache-2.0
"""Agent contribution in the viewer (``docs/guides/agent-contribution.md``, "In the viewer").

The viewer reads the document ``coperceive eval contribution report --json`` writes from one
place: ``<predictions root>/<clean run>/contribution.json``, beside the clean run's
``run.json``. Every read checks the file with the report's own checker
(:func:`coperceive.evaluation.contribution.check_document`) and refuses a document that names
another clean run, before any of it is served. Three bodies: the per-agent table with the
open scene's part of it, the listed box changes of one agent at one sample with both runs'
boxes, and the table export (the report's ``--csv`` text, with LF line ends). Like
:mod:`coperceive.evalview`, nothing here imports a web framework or writes; a request that
cannot be answered is an :class:`~coperceive.evalview.EvalViewError` with its HTTP status.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import cast

from coperceive.adapters.paths import PathError, confine
from coperceive.evaluation.contribution import check_document, csv_text
from coperceive.evaluation.predictions import PredictionError, check_run_id, check_scene_id
from coperceive.evalview import EvalViewError, frame_rows

CONTRIBUTION_FILE = "contribution.json"
"""The document's name in the clean run's directory."""

AGENT_KEYS = (
    *("agent_id", "run", "frames_with_agent", "net_detections", "measure", "counts"),
    *("all", "without", "difference"),
)
DOCUMENT_KEYS = ("evaluation", "moved_m", "difference", "measure")
BOX_KEYS = ("center", "size_lwh", "pose", "lines")
_CACHE_LIMIT = 4

_cache: dict[str, tuple[tuple[str, int, int], dict[str, object]]] = {}
# The routes run in a thread pool: reads and evictions of the cache take this lock.
_cache_lock = threading.Lock()


def _ids(run_id: str, scene_id: str | None = None) -> None:
    try:
        check_run_id(run_id)
        if scene_id is not None:
            check_scene_id(scene_id)
    except PredictionError as error:
        raise EvalViewError(str(error), status=400) from error


def _write_again(run_id: str) -> str:
    return (
        f"write it with `coperceive eval contribution report {run_id} RUN... --root SCENES "
        f"--json PREDICTIONS/{run_id}/{CONTRIBUTION_FILE}`"
    )


def _refused(run_id: str, why: str) -> EvalViewError:
    return EvalViewError(
        f"the contribution document beside run {run_id!r} cannot be shown: {why}; "
        f"{_write_again(run_id)} again",
        status=409,
    )


def read_document(root: Path, run_id: str) -> dict[str, object]:
    """The checked document beside ``run_id``. 404 when there is none; 409 when it cannot be
    read, fails the checker or names another clean run. Kept in memory per run while the
    file's time and size stay the same, so playback does not parse it at every sample."""
    _ids(run_id)
    try:
        path = confine(root, f"{run_id}/{CONTRIBUTION_FILE}")
        stat = path.stat()
    except PathError as error:
        raise EvalViewError(str(error), status=400) from error
    except OSError as error:
        raise EvalViewError(
            f"run {run_id!r} has no contribution document; {_write_again(run_id)} where the run's "
            "files are (for a cluster run: on the cluster, then choose Open predictions again)",
            status=404,
        ) from error
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    with _cache_lock:
        held = _cache.get(run_id)
    if held is not None and held[0] == key:
        return held[1]
    try:
        loaded: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError) as error:  # RecursionError: nested too deeply
        raise _refused(run_id, f"it cannot be read as JSON ({error})") from error
    try:
        problems = check_document(loaded)
    except OverflowError as error:  # a whole number that no float can hold
        why = "it is not a contribution document (a number in it is too large)"
        raise _refused(run_id, why) from error
    if problems:
        more = f" and {len(problems) - 1} more" if len(problems) > 1 else ""
        raise _refused(run_id, f"it is not a contribution document ({problems[0]}{more})")
    document = cast(dict[str, object], loaded)
    if document["clean_run"] != run_id:
        raise _refused(run_id, f"it is the document of clean run {document['clean_run']!r}")
    with _cache_lock:
        _cache.pop(run_id, None)
        while len(_cache) >= _CACHE_LIMIT:
            del _cache[next(iter(_cache))]
        _cache[run_id] = (key, document)
    return document


def _agents(document: Mapping[str, object]) -> list[dict[str, object]]:
    return cast(list[dict[str, object]], document["agents"])


def _scene(agent: Mapping[str, object], scene_id: str) -> dict[str, object] | None:
    scenes = cast(list[dict[str, object]], agent["scenes"])
    return next((scene for scene in scenes if scene["scene_id"] == scene_id), None)


def _ego_result(scene: Mapping[str, object] | None) -> list[dict[str, object]]:
    """The outputs the agent's totals and the measure cover; the overlay draws only these."""
    outputs = cast(list[dict[str, object]], scene["outputs"]) if scene is not None else []
    return [output for output in outputs if output["ego_result"]]


def _changes(output: Mapping[str, object]) -> list[dict[str, object]]:
    return cast(list[dict[str, object]], output["changes"])


def scene_view(root: Path, run_id: str, scene_id: str) -> dict[str, object]:
    """The per-agent table of the document beside ``run_id`` and its part for ``scene_id``.

    Per agent: its totals over the ego's result in every scene of the run, ``scene`` (the
    planned ego and every scored output of this scene without its list of changes, or null
    when the agent's run does not run this scene), ``not_run`` (the reason the document gives
    for such a scene, or null) and ``change_times_us``: the sample times of this scene at
    which the ego's result has a listed change.
    """
    _ids(run_id, scene_id)
    document = read_document(root, run_id)
    agents: list[dict[str, object]] = []
    for agent in _agents(document):
        scene = _scene(agent, scene_id)
        skipped = cast(list[dict[str, object]], agent["scenes_not_run"])
        reasons = [item["reason"] for item in skipped if item["scene_id"] == scene_id]
        item = {key: agent[key] for key in AGENT_KEYS}
        if scene is None:
            item["scene"] = None
        else:
            outputs = cast(list[dict[str, object]], scene["outputs"])
            shown = [{k: v for k, v in output.items() if k != "changes"} for output in outputs]
            item["scene"] = {"ego": scene["ego"], "outputs": shown}
        item["not_run"] = reasons[0] if reasons else None
        times = {cast(int, c["time_us"]) for o in _ego_result(scene) for c in _changes(o)}
        item["change_times_us"] = sorted(times)
        agents.append(item)
    body: dict[str, object] = {"clean_run": run_id, "scene_id": scene_id}
    body.update({key: document[key] for key in DOCUMENT_KEYS})
    body["agents"] = agents
    return body


def frame_view(
    root: Path, run_id: str, scene_id: str, agent_id: str, time_us: int
) -> dict[str, object]:
    """The listed changes of the ego's result at ``time_us`` when ``agent_id`` is left out,
    each with the box of the clean run (``box_all``) and of the run without the agent
    (``box_without``) as the frame rows give them (world frame), null on the side that has
    none. A listed box whose row, score or status is not the one its run's match table holds
    now is a 409: the run changed after the document was written."""
    _ids(run_id, scene_id)
    document = read_document(root, run_id)
    agents = _agents(document)
    agent = next((item for item in agents if item["agent_id"] == agent_id), None)
    if agent is None:
        known = ", ".join(repr(item["agent_id"]) for item in agents) or "none"
        raise EvalViewError(
            f"the contribution document of run {run_id!r} has no agent {agent_id!r} "
            f"(it has {known}); choose one of those",
            status=404,
        )
    without = str(agent["run"])
    listed = [
        (output, change)
        for output in _ego_result(_scene(agent, scene_id))
        for change in _changes(output)
        if change["time_us"] == time_us
    ]
    boxes: dict[str, dict[tuple[object, object, object], dict[str, object]]] = {}
    if listed:
        for side, run in (("all", run_id), ("without", without)):
            body = frame_rows(root, run, scene_id, time_us, compare=None)
            rows = cast(list[dict[str, object]], body["rows"])
            kept = [row for row in rows if row["kind"] == "prediction"]
            boxes[side] = {(row["agent_id"], row["source"], row["row"]): row for row in kept}
    changes: list[dict[str, object]] = []
    for output, change in listed:
        item: dict[str, object] = {"output_agent_id": output["agent_id"]}
        item.update({"source": output["source"], **change})
        for side, run in (("all", run_id), ("without", without)):
            row = change[f"row_{side}"]
            box: dict[str, object] | None = None
            if row is not None:
                found = boxes[side].get((output["agent_id"], output["source"], row))
                if found is None or (found["score"], found["status"]) != (
                    change[f"score_{side}"],
                    change[f"status_{side}"],
                ):
                    raise _refused(
                        run_id,
                        f"box {row} of run {run!r} at {time_us} us is not the box it lists "
                        "(the run was evaluated or written again after the document)",
                    )
                box = {key: found[key] for key in BOX_KEYS}
            item[f"box_{side}"] = box
        changes.append(item)
    return {
        "clean_run": run_id,
        "agent_id": agent_id,
        "run": without,
        "scene_id": scene_id,
        "time_us": time_us,
        "changes": changes,
    }


def table_csv(root: Path, run_id: str) -> str:
    """The table export of the document beside ``run_id``: the text ``--csv`` writes."""
    return csv_text(read_document(root, run_id))


def clear_cache() -> None:
    """Forget every document read (tests)."""
    with _cache_lock:
        _cache.clear()
