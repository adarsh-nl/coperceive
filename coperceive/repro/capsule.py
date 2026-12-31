# SPDX-License-Identifier: Apache-2.0
"""A capsule's content-derived ids, and the rules across fields its schema cannot state.

An id is the first 12 hex digits of the sha256 of canonical JSON: the text
``json.dumps(value, sort_keys=True, separators=(",", ":"))`` writes, encoded as UTF-8
(the rule ``config_sha256`` of an evaluation already uses). Key order and white space
in a file therefore never change an id; any changed value does, and so does ``64``
written as ``64.0``. Only JSON has such a text: a number that is not finite has none.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from typing import cast

from coperceive.repro.schema import ReproError

_ID_DIGITS = 12
#: The keys of a card that its ``id`` does not cover.
CARD_ID_EXCLUDES = ("id", "created_utc")
#: The key of an experiment block that its ``id`` does not cover.
EXPERIMENT_ID_EXCLUDES = ("id",)
_CHECKPOINT_KEYS = ("file_name", "sha256", "md5", "size_bytes")
#: The model option that carries an experiment's config overrides into its job (the model
#: plugin spec's config overrides; ``coperceive.models.overrides`` owns the format).
OVERRIDES_OPTION = "config_overrides"
#: The run id of a cell of a sweep (10 hex digits) or of a grid of experiments (12).
_CELL_RUN_ID = re.compile(r"(.+)-[0-9a-f]{10}(?:[0-9a-f]{2})?")


def canonical_json(value: object, what: str = "value") -> str:
    """The one text of a JSON value that ids are computed from.

    ``NaN``, ``Infinity`` and an object JSON cannot write have no such text, so they are a
    ``ReproError`` that names ``what`` and never a file no other reader can parse.
    """
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as error:
        raise ReproError(
            f"The {what} cannot be written as canonical JSON ({error}), so it has no id. "
            "Use JSON values only: finite numbers, text, true, false, null, lists, and "
            "objects with text keys."
        ) from None


def overrides_text(overrides: Iterable[Mapping[str, object]]) -> str:
    """The one text that carries config overrides into a job: JSON with sorted keys and no
    spaces of the ``{path, value}`` rows sorted by path, non-ASCII letters as themselves (so
    the text needs no backslash); the empty text for none. A value JSON cannot write is a
    ``ReproError``."""
    body = [{"path": item.get("path"), "value": item.get("value")} for item in overrides]
    body.sort(key=lambda item: [str(key) for key in cast(list[object], item["path"] or [])])
    if not body:
        return ""
    try:
        return json.dumps(
            body, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        )
    except (TypeError, ValueError) as error:
        raise ReproError(f"The config overrides cannot be written as JSON ({error}).") from None


def content_id(prefix: str, value: object, what: str = "value") -> str:
    """``<prefix>-`` plus the first 12 hex digits of the sha256 of ``value``'s canonical JSON."""
    digest = hashlib.sha256(canonical_json(value, what).encode("utf-8")).hexdigest()
    return f"{prefix}-{digest[:_ID_DIGITS]}"


def experiment_id(experiment: Mapping[str, object]) -> str:
    """The id of an ``experiment`` block: it hashes every key of the block except ``id``."""
    body = {key: value for key, value in experiment.items() if key not in EXPERIMENT_ID_EXCLUDES}
    return content_id("exp", body, "experiment block")


def card_id(card: Mapping[str, object]) -> str:
    """The id of a version 2 card: it hashes every top-level key except ``id`` and
    ``created_utc`` (so also the experiment block with its own id)."""
    body = {key: value for key, value in card.items() if key not in CARD_ID_EXCLUDES}
    return content_id("card", body, "card")


def scene_ids_sha256(scene_ids: Iterable[str]) -> str:
    """``experiment.split.scene_ids_sha256``: the sha256 of the sorted scene ids as UTF-8
    text, one per line, each followed by a line feed.

    A JSON file can hold half of a surrogate pair, which is not text and has no UTF-8
    form. It is hashed as the three bytes the same rule gives for it, so a file of that
    kind gets a hash, and a check of it an answer, instead of an encoding error.
    """
    text = "".join(f"{scene_id}\n" for scene_id in sorted(scene_ids))
    return hashlib.sha256(text.encode("utf-8", errors="surrogatepass")).hexdigest()


def capsule_problems(card: Mapping[str, object]) -> list[str]:
    """What the version 2 schema cannot say about a card it accepts. Empty means consistent.

    Call it only on a card that ``validate_card`` accepts: it reads the blocks without
    checking their shape again.
    """
    experiment = _object(card.get("experiment"))
    problems = [
        *_binding_problems(card.get("job"), _object(card.get("run"))),
        *_array_problems(card.get("job"), _object(card.get("run"))),
        *_agreement_problems(card, experiment),
        *_split_problems(_object(experiment.get("split"))),
        *training_problems(experiment, _object(card.get("run"))),
        *_override_problems(card.get("job"), experiment),
        *_repair_problems(card.get("job")),
    ]
    metrics = card.get("metrics")
    summary = _object(card.get("results")).get("summary")
    if isinstance(metrics, dict) and "by_scene" not in metrics and summary is None:
        problems.append(
            "metrics.by_scene is left out and results.summary is null, so the card states a "
            "score and holds none. Export the capsule again from the scored run."
        )
    expected = experiment_id(experiment)
    if experiment.get("id") != expected:
        problems.append(_id_problem("experiment.id", experiment.get("id"), expected))
    expected = card_id(card)
    if card.get("id") != expected:
        problems.append(_id_problem("id", card.get("id"), expected))
    return problems


def _id_problem(field: str, found: object, expected: str) -> str:
    return (
        f"{field} is {found}, but the content it stands for gives {expected}: the file was "
        "changed after it was written, or its id was not derived from its content. Export "
        "the capsule again instead of editing it."
    )


def _binding_problems(job: object, run: Mapping[str, object]) -> list[str]:
    """Rules of the ``job`` block: unique binding names, every option's binding present, and
    the job's run id equal to the run's."""
    if not isinstance(job, dict):
        return []
    block = cast(dict[str, object], job)
    problems: list[str] = []
    names = [_object(item).get("name") for item in _list(block.get("bindings"))]
    for name in sorted({str(name) for name in names if names.count(name) > 1}):
        problems.append(
            f"job.bindings lists the name {name} more than once, so a rerun could not tell "
            "which path it means. Export the capsule again."
        )
    for index, item in enumerate(_list(block.get("options"))):
        option = _object(item)
        value = option.get("value")
        if isinstance(value, str):
            continue
        binding = _object(value).get("binding")
        if binding not in names:
            problems.append(
                f"job.options[{index}] ({option.get('name')}) names the binding {binding}, "
                "which job.bindings does not list. Export the capsule again."
            )
    if block.get("run_id") != run.get("run_id"):
        problems.append(
            f"job.run_id is {block.get('run_id')} and run.run_id is {run.get('run_id')}: the "
            "job spec belongs to another run. Export the capsule from the run folder and the "
            "job spec of the same run."
        )
    return problems


def _array_problems(job: object, run: Mapping[str, object]) -> list[str]:
    """The rules of a run that was one task of a job array: the run and its job both say so
    and name the same task, the task is one of the array's, and the run's id is a cell id of
    the sweep or grid. A capsule without a job may still say which task the run was."""
    if not isinstance(job, dict):
        return []
    block = cast(dict[str, object], job)
    task = _object(run.get("scheduler")).get("array_task_id")
    array = _object(block.get("array"))
    if not array:
        if task is None:
            return []
        return [
            f"run.scheduler.array_task_id is {task}, but job has no array block: the run was a "
            "task of a job array, and this job spec is not that task's. Export the capsule "
            "again from the run."
        ]
    problems: list[str] = []
    index, tasks, base = array.get("task_index"), array.get("tasks"), str(array.get("run_id"))
    if cast(int, index) >= cast(int, tasks):
        problems.append(
            f"job.array.task_index is {index}, but the array has {tasks} tasks, counted from 0. "
            "Export the capsule again instead of editing it."
        )
    if array_run_id(str(block.get("run_id"))) != base:
        problems.append(
            f"job.run_id is {block.get('run_id')}, which is not a cell of the {array.get('kind')} "
            f"{base} that job.array names (a cell's id is that id, '-' and 10 or 12 hex digits). "
            "Export the capsule again instead of editing it."
        )
    if task != index:
        problems.append(
            f"run.scheduler.array_task_id is {task} and job.array.task_index is {index}: the job "
            "spec is another task's. Export the capsule again from the run."
        )
    if block.get("script_sha256") is not None:
        problems.append(
            "job.script_sha256 is set, but the run was a task of a job array, so no script of "
            "this job alone was written; job.array.script_sha256 is the script that ran. Export "
            "the capsule again instead of editing it."
        )
    return problems


def array_run_id(run_id: str) -> str | None:
    """The run id of the sweep or grid that ``run_id`` is a cell of by its form (``<id>-``
    and the 10 hex digits of a sweep's cell or the 12 of a grid's); ``None`` for another."""
    match = _CELL_RUN_ID.fullmatch(run_id)
    return None if match is None else match.group(1)


def _agreement_problems(card: Mapping[str, object], experiment: Mapping[str, object]) -> list[str]:
    """The version 1 fields that repeat a fact of the ``experiment`` block must agree with it.

    Two values agree when their canonical JSON is the same text, the rule the ids use: to
    Python ``1``, ``1.0`` and ``True`` are equal, and to an id they are three contents.
    """
    problems: list[str] = []
    top = _object(card.get("checkpoint"))
    inner = _object(experiment.get("checkpoint"))
    for key in _CHECKPOINT_KEYS:
        if key in top and not _same(top[key], inner.get(key)):
            problems.append(_disagreement(f"checkpoint.{key}", f"experiment.checkpoint.{key}"))
    if not _same(card.get("perturbation"), experiment.get("fault")):
        problems.append(_disagreement("perturbation", "experiment.fault"))
    split = _object(card.get("split")).get("scene_ids")
    if not _same(split, _object(experiment.get("split")).get("scene_ids")):
        problems.append(_disagreement("split.scene_ids", "experiment.split.scene_ids"))
    return problems


def _same(one: object, other: object) -> bool:
    return canonical_json(one) == canonical_json(other)


def _disagreement(outer: str, inner: str) -> str:
    return (
        f"{outer} and {inner} state the same fact and differ. A capsule writes both from one "
        "value; export the capsule again instead of editing it."
    )


def _override_problems(job: object, experiment: Mapping[str, object]) -> list[str]:
    """The job carries exactly the experiment's config overrides, in both directions: an
    experiment with ``config.overrides`` has a job whose ``config_overrides`` option (the
    one option value of the model plugin spec) is their canonical JSON, and a job that
    carries the option carries the experiment's. A capsule without a job reruns nothing, so
    a training's capsule, whose overrides are ``model train --override`` values and which has
    no job block, keeps them unchecked."""
    if not isinstance(job, dict):
        return []
    rows = [_object(item) for item in _list(cast(dict[str, object], job).get("options"))]
    found = [row.get("value") for row in rows if row.get("name") == OVERRIDES_OPTION]
    items = [_object(item) for item in _list(_object(experiment.get("config")).get("overrides"))]
    try:
        wanted = overrides_text(items)
    except ReproError as error:
        return [f"experiment.config.overrides: {error}"]
    if not found and not wanted:
        return []
    if not found:
        return [
            f"experiment.config.overrides gives {canonical_json(wanted)}, but job.options has "
            f"no {OVERRIDES_OPTION} option: a rerun of the job would not apply the overrides "
            "the experiment states. Export the capsule again from the run instead of editing "
            "it."
        ]
    carried = found[0]
    if carried == wanted:
        return []
    return [
        f"job.options {OVERRIDES_OPTION} is {canonical_json(carried)}, but "
        f"experiment.config.overrides gives {canonical_json(wanted)}: the job would not run "
        "the overrides the experiment states. Export the capsule again instead of editing it."
    ]


def _repair_problems(job: object) -> list[str]:
    """A job's repair corrects the poses of a faulted run, so the job has a fault spec, and
    each option is listed once."""
    block = _object(job)
    repair = _object(block.get("repair"))
    if not repair:
        return []
    problems: list[str] = []
    if block.get("perturbation") is None:
        problems.append(
            "job.repair names a repair method, but job.perturbation is null: a repair corrects "
            "the poses of a faulted run, and model run refuses --repair without --perturb. "
            "Export the capsule again instead of editing it."
        )
    for key in ("options", "given"):
        names = [_object(row).get("name") for row in _list(repair.get(key))]
        for name in sorted({str(name) for name in names if names.count(name) > 1}):
            problems.append(
                f"job.repair.{key} lists the option {name} more than once, so its value cannot "
                "be told. Export the capsule again instead of editing it."
            )
    return problems


def _split_problems(split: Mapping[str, object]) -> list[str]:
    """With the scene ids present, the count and the hash of the ids must be theirs."""
    scene_ids = split.get("scene_ids")
    if not isinstance(scene_ids, list):
        return []
    ids = [str(scene_id) for scene_id in cast(list[object], scene_ids)]
    problems: list[str] = []
    count = split.get("scene_count")
    if count is not None and count != len(ids):
        problems.append(
            f"experiment.split.scene_count is {count}, but scene_ids lists {len(ids)} scenes. "
            "Export the capsule again."
        )
    recorded = split.get("scene_ids_sha256")
    if recorded is not None and recorded != scene_ids_sha256(ids):
        problems.append(
            "experiment.split.scene_ids_sha256 is not the hash of the scene ids listed beside "
            "it. Export the capsule again."
        )
    return problems


def training_problems(
    experiment: Mapping[str, object], run: Mapping[str, object] | None = None
) -> list[str]:
    """The rules of a training: an experiment with a ``train`` block scores nothing and
    injects no fault, and continues from a checkpoint exactly when it names one; a run
    record's best checkpoint is one of its checkpoints, each epoch listed once."""
    problems: list[str] = []
    train = experiment.get("train")
    if isinstance(train, dict):
        block = cast(dict[str, object], train)
        evaluation = _object(experiment.get("eval"))
        if any(evaluation.get(key) is not None for key in ("preset", "protocol", "config_sha256")):
            problems.append(
                "experiment.eval is set, but the experiment trains (it has a train block) and a "
                "training job scores nothing. Set preset, protocol and config_sha256 to null, and "
                "evaluate the trained checkpoint in an experiment of its own."
            )
        seed = _object(experiment.get("seeds")).get("fault")
        if experiment.get("fault") is not None or seed is not None:
            problems.append(
                "experiment.fault or seeds.fault is set, but a training job injects no fault. "
                "Set both to null."
            )
        named = _object(experiment.get("checkpoint")).get("file_name") is not None
        if bool(block.get("resume")) != named:
            problems.append(
                "experiment.train.resume says the training continues from a checkpoint, but "
                "checkpoint.file_name names none. Name the checkpoint's file, or set "
                "train.resume to false."
                if block.get("resume")
                else "experiment.checkpoint names a checkpoint, but train.resume is false: a "
                "training that starts fresh loads none. Set train.resume to true, or the "
                "checkpoint's fields to null."
            )
    record = _object((run or {}).get("training"))
    if record:
        epochs = [_object(item).get("epoch") for item in _list(record.get("checkpoints"))]
        names = [_object(item).get("file_name") for item in _list(record.get("checkpoints"))]
        if len(set(map(str, epochs))) != len(epochs):
            problems.append("run.training.checkpoints lists an epoch more than once.")
        if record.get("best") is not None and record.get("best") not in names:
            problems.append(
                f"run.training.best is {record.get('best')}, which run.training.checkpoints "
                "does not list."
            )
    return problems


def _object(value: object) -> Mapping[str, object]:
    return cast(dict[str, object], value) if isinstance(value, dict) else {}


def _list(value: object) -> list[object]:
    return cast(list[object], value) if isinstance(value, list) else []
