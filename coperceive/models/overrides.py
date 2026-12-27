# SPDX-License-Identifier: Apache-2.0
"""Config overrides of a model run: one option value, checked by the plugin (spec §Config
overrides).

A model that can run with changed values of its checkpoint's own config declares the
option ``config_overrides`` (type ``str``, default empty) and the manifest command
``commands.config_overrides``. The option's value is canonical JSON (sorted keys, no
spaces, non-ASCII letters as themselves) of a list of
``{"path": [key, ...], "value": value}`` sorted by path, in the shape of a capsule
experiment's ``config.overrides`` (``coperceive.repro.capsule.overrides_text``). The text
must fit a job spec's option value, so a text value holds no double quote and the whole
text at most 2048 characters. Because the value is one canonical text, the cache key
(the effective options), ``run.json``'s ``provenance.options`` and the job line of both
renderers hold the same bytes for the same overrides.

This module owns the format and the one call of the plugin's command that checks
overrides against the checkpoint's own config and returns the diff. It imports nothing of
``coperceive.models`` so that the manifest code can use it.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import cast

from coperceive.errors import CoperceiveError
from coperceive.repro.capsule import overrides_text
from coperceive.repro.schema import ReproError, fits

OPTION = "config_overrides"
COMMAND = "config_overrides"
MAX_OVERRIDES = 64
MAX_TEXT = 2048  # the job spec's limit for one option value
MAX_DEPTH = 16
CHECK_TIMEOUT_S = 120
_ANSWER_MAX = 1 << 20


class OverridesError(CoperceiveError):
    """Overrides that are not in the format, or that the plugin refused. The message says
    what to change."""


@dataclass(frozen=True)
class Override:
    path: tuple[str, ...]
    value: object


@dataclass(frozen=True)
class DiffRow:
    """One override as the plugin checked it: the base config's value and the new one."""

    path: tuple[str, ...]
    base: object
    value: object


@dataclass(frozen=True)
class Diff:
    config: str  # where the plugin read the base config, in its own words
    base_sha256: str | None
    rows: tuple[DiffRow, ...]


def canonical(overrides: Sequence[Override]) -> str:
    """The option value for ``overrides``: canonical JSON of the list sorted by path; the
    empty text for none. Duplicate paths, or one path inside another, are refused."""
    items = sorted(overrides, key=lambda item: item.path)
    for first, second in zip(items, items[1:], strict=False):
        if second.path[: len(first.path)] == first.path:
            what = "twice" if first.path == second.path else f"inside {dotted(first.path)}"
            raise OverridesError(
                f"config override {dotted(second.path)} is given {what}; give each value "
                "once, and override values, not the sections that hold them."
            )
    try:
        text = overrides_text({"path": list(item.path), "value": item.value} for item in items)
    except ReproError as exc:
        raise OverridesError(str(exc)) from None
    if text and not fits(text, "label"):
        raise OverridesError(
            f"the overrides as one {OPTION} text do not fit a job's option value: at most "
            f"{MAX_TEXT} characters, and no double quote in a text value."
        )
    return text


def parse(text: str) -> tuple[Override, ...]:
    """The overrides an option value holds; the empty text holds none. The value must be
    the canonical text itself, so that the same overrides are always the same bytes."""
    if text == "":
        return ()
    if len(text) > MAX_TEXT:
        raise OverridesError(
            f"{OPTION} holds {len(text)} characters, over the limit of {MAX_TEXT} (one option "
            "value of a job); override fewer values."
        )
    try:
        document: object = json.loads(text)
    except ValueError as exc:
        raise OverridesError(f"{OPTION} is not JSON ({exc}). {_SHAPE}") from None
    if not isinstance(document, list) or not document:
        raise OverridesError(f"{OPTION} is not a non-empty JSON list. {_SHAPE}")
    entries = cast(list[object], document)
    if len(entries) > MAX_OVERRIDES:
        raise OverridesError(f"{OPTION} holds {len(entries)} overrides; at most {MAX_OVERRIDES}.")
    overrides = tuple(_override(index, entry) for index, entry in enumerate(entries))
    wanted = canonical(overrides)
    if text != wanted:
        raise OverridesError(
            f"{OPTION} is not written in its one canonical form (sorted keys, no spaces, the "
            f"overrides sorted by path). Write it as: {wanted}"
        )
    return overrides


_SHAPE = 'Write a list such as [{"path":["section","key"],"value":0.5}].'


def _override(index: int, entry: object) -> Override:
    where = f"{OPTION} item {index + 1}"
    if not isinstance(entry, dict) or set(cast(dict[str, object], entry)) != {"path", "value"}:
        raise OverridesError(f"{where} is not an object with exactly path and value. {_SHAPE}")
    item = cast(dict[str, object], entry)
    path = item["path"]
    if not isinstance(path, list) or not 1 <= len(cast(list[object], path)) <= MAX_DEPTH:
        raise OverridesError(f"{where}: path is a list of 1 to {MAX_DEPTH} keys. {_SHAPE}")
    keys = cast(list[object], path)
    if not all(isinstance(key, str) and fits(key, "name") for key in keys):
        raise OverridesError(
            f"{where}: every key of path is a name of the config (text without '/', '\\', "
            "'@' or control characters, no space at its start or end)."
        )
    value = item["value"]
    if isinstance(value, dict) or not fits(value, "value"):
        raise OverridesError(
            f"{where}: the value of {dotted(cast(list[str], keys))} is a number, true, false, "
            "text or a list of these; text holds no path, address, '\\' or '@'."
        )
    return Override(tuple(cast(list[str], keys)), value)


def dotted(path: Sequence[str]) -> str:
    """A path as people read it; never parsed back (a key may hold a dot)."""
    return ".".join(path)


def value_text(value: object) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def diff_lines(diff: Diff) -> list[str]:
    """The diff as text: the base config it was checked against, then one line per value."""
    digest = f", sha256 {diff.base_sha256}" if diff.base_sha256 else ""
    where = f"{diff.config}{digest}"
    lines = [f"config overrides, checked against the checkpoint's own config ({where}):"]
    lines += [
        f"  {dotted(row.path)}: {value_text(row.base)} -> {value_text(row.value)}"
        for row in diff.rows
    ]
    if not diff.rows:
        lines.append("  none: the run uses the checkpoint's own config")
    else:
        # The model plugin spec: the child checks them again in configure and refuses what
        # it cannot apply. This check reads the config only; it runs no parser of it.
        lines.append(
            "  checked again when the job loads the model: a value that the config's own "
            "parser computes is refused then"
        )
    return lines


def diff_json(diff: Diff) -> dict[str, object]:
    return {
        "format": "coperceive-config-overrides",
        "format_version": 1,
        "config": diff.config,
        "base_sha256": diff.base_sha256,
        "overrides": [
            {"path": list(row.path), "base": row.base, "value": row.value} for row in diff.rows
        ],
    }


def run_check(
    argv: Sequence[str],
    *,
    env: Mapping[str, str],
    cwd: str,
    options: Mapping[str, object],
    overrides: Sequence[Override],
) -> Diff:
    """Run the plugin's ``commands.config_overrides`` once: it reads
    ``{"options": ..., "overrides": [...]}`` on standard input and answers one JSON object,
    ``{"config", "base_sha256", "overrides": [{"path", "base", "value"}]}`` with exit 0, or
    ``{"error": "..."}`` with exit 1 when it refuses."""
    request = {
        "options": dict(options),
        "overrides": [{"path": list(item.path), "value": item.value} for item in overrides],
    }
    try:
        done = subprocess.run(  # noqa: S603 - argv list from the manifest, no shell
            list(argv),
            input=json.dumps(request),
            capture_output=True,
            text=True,
            env=dict(env),
            cwd=cwd,
            timeout=CHECK_TIMEOUT_S,
            check=False,
        )
    except FileNotFoundError:
        raise OverridesError(
            f"The plugin's interpreter {argv[0]} does not exist here, so the overrides cannot "
            "be checked against the checkpoint's config. Pass --plugin-python with the "
            "plugin's python on this machine."
        ) from None
    except subprocess.TimeoutExpired:
        raise OverridesError(
            f"The plugin did not check the overrides within {CHECK_TIMEOUT_S} s; read the "
            "checkpoint archive's size and place, then try again."
        ) from None
    answer = _answer(done.stdout)
    error = answer.get("error")
    if done.returncode != 0 or error is not None:
        message = error if isinstance(error, str) and error else done.stderr.strip()
        raise OverridesError(
            "The plugin refused the config overrides: "
            + (message or f"its check ended with exit {done.returncode} and no message")
        )
    return _diff(answer, overrides)


def _answer(stdout: str) -> dict[str, object]:
    text = stdout.strip()
    if len(text) > _ANSWER_MAX:
        raise OverridesError("The plugin's answer to the overrides check is too large.")
    try:
        answer: object = json.loads(text) if text else None
    except ValueError:
        answer = None
    if not isinstance(answer, dict):
        raise OverridesError(
            "The plugin's overrides check printed no JSON object; run it again and read its "
            "error output."
        )
    return cast(dict[str, object], answer)


def _diff(answer: Mapping[str, object], overrides: Sequence[Override]) -> Diff:
    rows = answer.get("overrides")
    config = answer.get("config")
    digest = answer.get("base_sha256")
    if not isinstance(rows, list) or not isinstance(config, str):
        raise OverridesError("The plugin's overrides check answered without config or overrides.")
    if digest is not None and not (isinstance(digest, str) and fits(digest, "sha256")):
        raise OverridesError("The plugin's overrides check answered a base_sha256 that is not one.")
    found: list[DiffRow] = []
    for row in cast(list[object], rows):
        item = cast(dict[str, object], row) if isinstance(row, dict) else {}
        path = item.get("path")
        keys = tuple(cast(list[str], path)) if isinstance(path, list) else ()
        found.append(DiffRow(keys, item.get("base"), item.get("value")))
    asked = [(item.path, item.value) for item in sorted(overrides, key=lambda item: item.path)]
    if [(row.path, row.value) for row in found] != asked:
        raise OverridesError(
            "The plugin's overrides check answered for other values than it was asked for; "
            "the plugin and this coperceive disagree on the format."
        )
    return Diff(config=config, base_sha256=digest, rows=tuple(found))


__all__ = [
    "COMMAND",
    "OPTION",
    "Diff",
    "DiffRow",
    "Override",
    "OverridesError",
    "canonical",
    "diff_json",
    "diff_lines",
    "dotted",
    "parse",
    "run_check",
]
