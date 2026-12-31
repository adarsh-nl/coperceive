# SPDX-License-Identifier: Apache-2.0
"""The leaderboard: capsules submitted by pull request, checked, and grouped into tables.

A leaderboard capsule is the leaderboard form of a capsule (repro card version 2):
:func:`prepare` writes it from the capsule a run exported. It names no site (no job, no
scheduler request, no module, no path, no job number) and no scene (the scenes are a count
and the hash of their sorted ids), and it leaves out the two free-form fields that could name
either: the pipeline's arguments and the plugin's own report. :func:`capsule_problems` is
every rule a capsule on the board must pass; :func:`check_folder` applies them to a
leaderboard folder and :func:`build_board` groups what it accepted into ``board.json``, which
the site build renders (``site/vite-leaderboard.ts``). Results scored under different
evaluation presets are never in one table. ``maintainers.json`` beside the board lists the
capsules of the project's own runs; a capsule cannot claim that label itself. The design is
``docs/design/v02-b12-leaderboard.md``.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from coperceive.evaluation.presets import EvalPreset, PresetError, get_preset
from coperceive.evaluation.requirements import NO_NOISE
from coperceive.evaluation.scoring import config_sha256
from coperceive.repro.capsule import canonical_json, card_id, experiment_id
from coperceive.repro.export import card_text, check_card
from coperceive.repro.schema import CAPSULE_VERSION, ReproError
from coperceive.repro.scrub import leaks

BOARD_FORMAT = "coperceive-leaderboard"
BOARD_VERSION = 1
BOARD_FILE = "board.json"
CAPSULES = "capsules"
#: Which capsules are the project's own verified runs: ``{"maintainers_runs": [card ids]}``.
#: Reviewed with the pull request that changes it. A folder without the file lists none.
MAINTAINERS_FILE = "maintainers.json"
MAINTAINERS_KEY = "maintainers_runs"
#: A leaderboard capsule holds no per-scene list, so it stays small; a larger file is refused.
CAPSULE_LIMIT = 1024 * 1024
#: What the leaderboard form clears: the dotted field and the value it gets there. The first
#: eight name a site, the next three name scenes. The last two are free-form and may name
#: either: the pipeline's arguments (their values hold the same root-relative paths as
#: ``paths``) and the plugin's own report (its metrics file, copied whole).
CLEARED: tuple[tuple[str, object], ...] = (
    ("job", None),
    ("resources.gpus", None),
    ("resources.time", None),
    ("resources.memory", None),
    ("environment.modules", []),
    ("paths", []),
    ("run.scheduler.job_id", None),
    ("run.scheduler.array_task_id", None),
    ("split.scene_ids", None),
    ("experiment.split.scene_ids", None),
    ("run.outputs.boxes", None),
    ("pipeline.arguments", []),
    ("pipeline_report", None),
)
#: The capsules folder holds this file and capsules named ``<id>.json``. Both this check and
#: the site build (``capsuleFileProblems`` in ``site/src/leaderboard/render.ts``) skip it and
#: hidden entries (a name that starts with ``.``) and take every other entry as a capsule.
README = "README.md"
_PREPARE = "coperceive repro leaderboard prepare CAPSULE --out FOLDER"
_EXPORT = "export the capsule again (coperceive repro export RUN --capsule) and prepare it"
_CARD_REMEDY = f"{_EXPORT}; do not edit a capsule by hand"
_LEAK_REMEDY = (
    "a capsule on the board is public, so remove that value from the run's files or "
    f"settings, then {_EXPORT}"
)


@dataclass(frozen=True)
class Entry:
    """One accepted capsule of a leaderboard folder."""

    file: str
    sha256: str
    capsule: Mapping[str, object]
    maintainers: bool = False


def prepare(capsule: object) -> dict[str, object]:
    """The leaderboard form of ``capsule``. Raises ``ReproError`` naming the first rule the
    capsule breaks, other than the fields the form clears."""
    problems = capsule_problems(capsule, form=False)
    if problems:
        raise ReproError(_refusal("The leaderboard capsule was not written", problems))
    copy = cast(dict[str, object], json.loads(canonical_json(capsule)))
    unknown = set(cast(list[str], copy["unknown"]))
    for field, value in CLEARED:
        if canonical_json(_get(copy, field)) != canonical_json(value):
            _set(copy, field, value)
            unknown.add(field)
    metrics = copy.get("metrics")
    if isinstance(metrics, dict):
        cast(dict[str, object], metrics).pop("by_scene", None)
    copy["unknown"] = sorted(unknown)
    experiment = cast(dict[str, object], copy["experiment"])
    experiment["id"] = experiment_id(experiment)
    copy["id"] = card_id(copy)
    problems = capsule_problems(copy)
    if problems:
        raise ReproError(_refusal("The leaderboard capsule was not written", problems))
    return copy


def capsule_problems(capsule: object, *, form: bool = True) -> list[str]:
    """Every rule a capsule on the board breaks, each naming its field. Empty means it may
    be listed. ``form=False`` leaves out the fields :func:`prepare` clears."""
    if not isinstance(capsule, dict):
        return ["the file is not a JSON object: put one capsule in each file"]
    card = cast(dict[str, object], capsule)
    if card.get("schema_version") != CAPSULE_VERSION:
        return [
            f"schema_version is {card.get('schema_version')!r}, not {CAPSULE_VERSION}: the board "
            f"lists capsules only; {_EXPORT}"
        ]
    problems = check_card(card)
    if problems:
        leaked = set(leaks(card))
        return [_with_remedy(problem, problem in leaked) for problem in problems]
    if form:
        problems.extend(_form_problems(card))
    experiment = _object(card.get("experiment"))
    preset, preset_problems = _preset(experiment)
    problems.extend(preset_problems)
    problems.extend(_completeness(card, experiment))
    if preset is not None:
        problems.extend(_ranking(card, preset))
    return problems


def check_folder(folder: Path) -> tuple[list[Entry], list[str]]:
    """The capsules of a leaderboard folder (the entries :func:`capsule_files` takes) that
    may be listed, and every problem, each starting with the file it is about."""
    entries: list[Entry] = []
    ours, problems = maintainers_runs(folder)
    seen: dict[str, str] = {}
    for path in capsule_files(folder):
        where = f"{CAPSULES}/{path.name}"
        if path.is_symlink() or not path.is_file():
            problems.append(
                f"{where}: is not a file. The {CAPSULES} folder holds only {README} and "
                "capsule files: move it out of the folder"
            )
            continue
        capsule, data, read_problem = read_capsule(path)
        found = [read_problem] if read_problem else capsule_problems(capsule)
        if not found:
            card = cast(dict[str, object], capsule)
            if path.name != f"{card['id']}.json":
                found.append(f"the file is named {path.name}; name it {card['id']}.json")
            exp = str(_object(card["experiment"])["id"])
            if exp in seen:
                found.append(
                    f"experiment.id {exp} is already listed by {seen[exp]}: an experiment "
                    "is on the board once. Remove one of the two files."
                )
            if not found:
                seen[exp] = where
        if found:
            problems.extend(f"{where}: {problem}" for problem in found)
        else:
            digest = hashlib.sha256(data).hexdigest()
            card = cast(dict[str, object], capsule)
            entries.append(Entry(path.name, digest, card, str(card["id"]) in ours))
    return entries, problems


def maintainers_runs(folder: Path) -> tuple[frozenset[str], list[str]]:
    """The card ids ``<folder>/maintainers.json`` lists, and every problem of that file. An id
    whose capsule is not in the folder is a problem: a label must never outlive its result."""
    path = folder / MAINTAINERS_FILE
    if not path.exists():
        return frozenset(), []
    shape = f'{{"{MAINTAINERS_KEY}": ["card-...", ...]}}, the ids of capsules in {CAPSULES}/'
    try:
        document: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as error:
        return frozenset(), [
            f"{MAINTAINERS_FILE}: the file cannot be read as JSON ({error}); write it as {shape}"
        ]
    listed = _object(document).get(MAINTAINERS_KEY)
    ids = [item for item in _list(listed) if isinstance(item, str)]
    if list(_object(document)) != [MAINTAINERS_KEY] or ids != listed:
        return frozenset(), [f"{MAINTAINERS_FILE}: is not a list of card ids; write it as {shape}"]
    present = {item.name for item in capsule_files(folder)}
    problems = [
        f"{MAINTAINERS_FILE}: {card} is listed more than once; keep one"
        for card in sorted({card for card in ids if ids.count(card) > 1})
    ]
    problems.extend(
        f"{MAINTAINERS_FILE}: {card} has no file {CAPSULES}/{card}.json; remove the id, or add "
        "its capsule"
        for card in sorted(set(ids))
        if f"{card}.json" not in present
    )
    return frozenset(ids), problems


def capsule_files(folder: Path) -> list[Path]:
    """Every entry of ``<folder>/capsules`` but its ``README.md`` and hidden entries, in name
    order; none when the folder is absent. The site build takes the same entries."""
    capsules = folder / CAPSULES
    if not capsules.is_dir():
        return []
    shown = (path for path in capsules.iterdir() if not path.name.startswith("."))
    return sorted(path for path in shown if path.name != README)


def read_capsule(path: Path) -> tuple[object, bytes, str | None]:
    """The decoded file, its bytes, and what stops it being read (``None`` when nothing)."""
    try:
        size = path.stat().st_size
        if size > CAPSULE_LIMIT:
            problem = (
                f"the file has {size} bytes, more than the {CAPSULE_LIMIT} a leaderboard "
                f"capsule may have; write it with {_PREPARE}"
            )
            return None, b"", problem
        data = path.read_bytes()
        return json.loads(data.decode("utf-8")), data, None
    except (OSError, UnicodeDecodeError, ValueError) as error:
        return None, b"", f"the file cannot be read as JSON ({error}); write it with {_PREPARE}"


def build_board(entries: Sequence[Entry]) -> dict[str, object]:
    """``board.json``: one table per dataset, scene set and evaluation preset, each ranked by
    the pooled mean AP over all classes at the preset's display threshold."""
    groups: dict[str, tuple[dict[str, object], list[dict[str, object]]]] = {}
    for entry in entries:
        table, row = _table_and_row(entry)
        key = canonical_json(table)
        groups.setdefault(key, (table, []))[1].append(row)
    tables: list[dict[str, object]] = []
    for key in sorted(groups):
        table, rows = groups[key]
        rows.sort(key=lambda row: (-cast(float, row["ranked_by"]), str(row["card_id"])))
        for index, row in enumerate(rows):
            same = index and rows[index - 1]["ranked_by"] == row["ranked_by"]
            row["rank"] = rows[index - 1]["rank"] if same else index + 1
        tables.append({**table, "rows": rows})
    return {"format": BOARD_FORMAT, "format_version": BOARD_VERSION, "tables": tables}


def board_text(board: Mapping[str, object]) -> str:
    """The one text of a board: indented JSON with sorted keys and a final line feed."""
    return json.dumps(board, indent=2, sort_keys=True, allow_nan=False) + "\n"


def board_problems(folder: Path, entries: Sequence[Entry]) -> list[str]:
    """Whether ``<folder>/board.json`` is the board :func:`build_board` writes."""
    path = folder / BOARD_FILE
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        text = f"unreadable: {error}"
    if text == board_text(build_board(entries)):
        return []
    return [
        f"{BOARD_FILE} is not the board the capsules give: run coperceive repro leaderboard "
        f"build {folder} and commit {BOARD_FILE} with the capsules"
    ]


def _with_remedy(problem: str, leak: bool) -> str:
    """A problem of the card check, with what to do when it does not say so already."""
    if leak:
        return f"{problem}: {_LEAK_REMEDY}"
    if "export the capsule" in problem.lower():
        return problem
    return f"{problem}; {_CARD_REMEDY}"


def _form_problems(card: Mapping[str, object]) -> list[str]:
    problems = [
        f"{field} holds a value: a leaderboard capsule names no site and no scene. Write the "
        f"leaderboard form with {_PREPARE}"
        for field, value in CLEARED
        if canonical_json(_get(card, field)) != canonical_json(value)
    ]
    if "by_scene" in _object(card.get("metrics")):
        problems.append(
            "metrics.by_scene lists scores per scene: a leaderboard capsule names no scene. "
            f"Write the leaderboard form with {_PREPARE}"
        )
    return problems


def _preset(experiment: Mapping[str, object]) -> tuple[EvalPreset | None, list[str]]:
    """The preset lock: a built-in preset by id and hash, and the config it fixes."""
    evaluation = _object(experiment.get("eval"))
    reference = _object(evaluation.get("preset"))
    if not reference:
        return None, [
            "experiment.eval.preset is null: the board ranks results scored under a built-in "
            "evaluation preset only. Score the run with coperceive eval run --preset ID "
            "(coperceive eval presets list names them) and export the capsule again"
        ]
    try:
        preset = get_preset(str(reference.get("id")))
    except PresetError as error:
        return None, [f"experiment.eval.preset.id: {error}"]
    problems: list[str] = []
    if reference.get("sha256") != preset.sha256:
        problems.append(
            f"experiment.eval.preset.sha256 is {reference.get('sha256')}, but the built-in "
            f"preset {preset.id} has {preset.sha256}: the run was scored under other rules. "
            "Score it again with this coperceive and export the capsule again"
        )
    if evaluation.get("config_sha256") != config_sha256(preset.config):
        problems.append(
            "experiment.eval.config_sha256 is not the hash of the config of the preset "
            f"{preset.id}: the scenes were scored with other rules than the preset fixes. "
            "Score the run again with --preset and export the capsule again"
        )
    return preset, problems


def _completeness(card: Mapping[str, object], experiment: Mapping[str, object]) -> list[str]:
    """Every scene of the capsule's split run and scored, and the facts a table needs."""
    problems: list[str] = []
    run = _object(card.get("run"))
    split = _object(experiment.get("split"))
    summary = _object(_object(card.get("results")).get("summary"))
    if run.get("status") != "complete":
        problems.append(
            f"run.status is {run.get('status')}: the board lists runs that ran every scene to "
            f"the end. Run the model again over the whole split and {_EXPORT}"
        )
    if not summary:
        problems.append(
            "results.summary is null: the capsule holds no pooled scores to rank. Score the "
            f"run with coperceive eval run --preset ID and {_EXPORT}"
        )
    count = split.get("scene_count")
    if count is None or split.get("scene_ids_sha256") is None:
        problems.append(
            "experiment.split.scene_count or scene_ids_sha256 is unknown, so the scenes "
            f"cannot be compared with other results; {_EXPORT}"
        )
    for field, value in (
        ("run.counts.scenes", _object(run.get("counts")).get("scenes")),
        ("results.summary.scenes_evaluated", summary.get("scenes_evaluated")),
    ):
        if count is not None and value != count:
            problems.append(
                f"{field} is {value}, but the split has {count} scenes: every scene of the split "
                f"must be run and scored. Score the run over every scene and {_EXPORT}"
            )
    dataset = _object(experiment.get("dataset"))
    if dataset.get("id") is None:
        problems.append(
            'experiment.dataset.id is unknown: put a dataset.json holding {"id": ..., '
            f'"version": ...}} beside the scenes, then {_EXPORT}'
        )
    if _object(experiment.get("checkpoint")).get("sha256") is None:
        problems.append(
            "experiment.checkpoint.sha256 is unknown: pass --checkpoint with a copy of the "
            f"checkpoint the run loaded when you {_EXPORT}"
        )
    if experiment.get("fault") is not None:
        problems.append(
            "experiment.fault is set: the run had faults injected, and the board ranks runs "
            "without faults. Submit a run without --perturb"
        )
    noise = run.get("eval_noise")
    if noise not in (None, NO_NOISE):
        problems.append(
            f"run.eval_noise is {noise}: the plugin added noise to its inputs, and the board "
            "ranks noise-free runs. Submit a run evaluated without noise"
        )
    return problems


def _ranking(card: Mapping[str, object], preset: EvalPreset) -> list[str]:
    if _ranked_by(card, preset) is not None:
        return []
    return [
        "results.summary has no pooled row (agent_id and source null) with a mean AP over all "
        f"classes at {preset.config.display_threshold}, the display threshold of the preset "
        f"{preset.id}, so it cannot be ranked. Score the run with --preset {preset.id} and "
        f"{_EXPORT}"
    ]


def _pooled(card: Mapping[str, object]) -> Mapping[str, object]:
    summary = _object(_object(card.get("results")).get("summary"))
    for row in _list(summary.get("rows")):
        item = _object(row)
        if item.get("agent_id") is None and item.get("source") is None:
            return item
    return {}


def _map_at(row: Mapping[str, object], threshold: float) -> float | None:
    for score in _list(row.get("scores")):
        item = _object(score)
        value = item.get("map_all")
        if item.get("threshold") == threshold and isinstance(value, int | float):
            return float(value)
    return None


def _ranked_by(card: Mapping[str, object], preset: EvalPreset) -> float | None:
    return _map_at(_pooled(card), preset.config.display_threshold)


def _table_and_row(entry: Entry) -> tuple[dict[str, object], dict[str, object]]:
    card = entry.capsule
    experiment = _object(card["experiment"])
    dataset = _object(experiment["dataset"])
    split = _object(experiment["split"])
    model = _object(experiment["model"])
    run = _object(card["run"])
    code = _object(run["code"])
    preset = get_preset(str(_object(_object(experiment["eval"])["preset"])["id"]))
    thresholds = list(preset.config.thresholds)
    table: dict[str, object] = {
        "dataset": {"id": dataset["id"], "version": dataset["version"]},
        "split": {
            "name": split["name"],
            "scene_count": split["scene_count"],
            "scene_ids_sha256": split["scene_ids_sha256"],
        },
        "preset": {
            "id": preset.id,
            "sha256": preset.sha256,
            "title": preset.title,
            "criterion": preset.config.criterion,
            "thresholds": thresholds,
            "display_threshold": preset.config.display_threshold,
        },
    }
    pooled = _pooled(card)
    row: dict[str, object] = {
        "file": entry.file,
        "file_sha256": entry.sha256,
        "card_id": card["id"],
        "maintainers_run": entry.maintainers,
        "experiment_id": experiment["id"],
        "plugin": model["plugin"],
        "model": model["key"],
        "plugin_version": model["plugin_version"],
        "checkpoint_sha256": _object(experiment["checkpoint"])["sha256"],
        "map": [_map_at(pooled, threshold) for threshold in thresholds],
        "ranked_by": _ranked_by(card, preset),
        "gt": pooled.get("gt"),
        "scenes_evaluated": _object(_object(card["results"])["summary"])["scenes_evaluated"],
        "gpu": _object(run["hardware"])["gpu"],
        "plugin_commit": code["plugin_commit"],
        "coperceive_commit": code["coperceive_commit"],
        "coperceive_changed": code.get("coperceive_changed"),
        "coperceive_version": _object(card["coperceive"])["version"],
        "created_utc": card["created_utc"],
    }
    return table, row


def _refusal(what: str, problems: Sequence[str]) -> str:
    more = f" (and {len(problems) - 1} more)" if len(problems) > 1 else ""
    return f"{what}: {problems[0]}{more}."


def write_capsule(capsule: Mapping[str, object], out: Path) -> Path:
    """Write the leaderboard form with the bytes ``repro export`` writes, and return the file
    written. ``out`` is a file when its name ends in ``.json`` and it is not a folder;
    otherwise it is a folder, made when missing, and the file is ``<out>/<id>.json``."""
    folder = out.is_dir() or out.suffix.lower() != ".json"
    dest = out / f"{capsule['id']}.json" if folder else out
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(card_text(capsule), encoding="utf-8")
    return dest


def _get(document: Mapping[str, object], field: str) -> object:
    value: object = document
    for key in field.split("."):
        value = _object(value).get(key)
    return value


def _set(document: dict[str, object], field: str, value: object) -> None:
    *parents, leaf = field.split(".")
    target = document
    for key in parents:
        target = cast(dict[str, object], target[key])
    target[leaf] = value


def _object(value: object) -> Mapping[str, object]:
    return cast(dict[str, object], value) if isinstance(value, dict) else {}


def _list(value: object) -> list[object]:
    return cast(list[object], value) if isinstance(value, list) else []
