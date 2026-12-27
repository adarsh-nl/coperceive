# SPDX-License-Identifier: Apache-2.0
# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false
# pyright: reportUnknownArgumentType=false, reportMissingTypeArgument=false
"""Config overrides of an evaluation: checked against the checkpoint's own config, then set.

The option ``config_overrides`` holds a JSON list of ``{"path": [key, ...], "value": v}``
(coperceive writes it in one canonical form; the model plugin spec's config overrides).
No schema of an OpenCOOD config exists, so the checkpoint's own ``config.yaml`` is the
schema: every key of the path must exist there, the value must be of the kind the config
holds, and keys that name code, that the plugin sets itself or that it never applies are
refused. Each refusal says which value and why, all of them at once.

The values are set on the config as the file holds it, *before* its ``yaml_parser`` runs, so
values the parser computes from them (grid sizes, anchor counts) follow. A value the parser
itself computes would be set back by it: it is checked again after the parser and refused.
An override changes the one place its path names, as for the training entry's overrides,
so a value the file shares with other places through a YAML anchor is refused unless every
one of those places is overridden too: the config's copies would otherwise disagree.

Standard library and numpy only, Python 3.7 like the rest of the worker.
"""

from __future__ import annotations

import json
import math
from collections import OrderedDict
from typing import Any, Dict, List, Set, Tuple

import numpy as np

OPTION = "config_overrides"
SCORE_THRESHOLD = ("postprocess", "target_args", "score_threshold")
# Keys that name code: the model, dataset, pre- and post-processor, loss and optimiser
# classes are all `core_method`, and `yaml_parser` names the parser function.
_CODE_KEY = "core_method"
_REFUSED_PATHS: Dict[Tuple[str, ...], str] = {
    ("yaml_parser",): "names the config's parser function",
    ("root_dir",): "is set by the plugin itself (the dataset roots are not used)",
    ("validate_dir",): "is set by the plugin itself (the dataset roots are not used)",
}
_RECORDED_ONLY = "wild_setting"

Override = Tuple[Tuple[str, ...], Any]
Row = Dict[str, Any]


class OverrideRefused(ValueError):
    """An override that the checkpoint's config cannot take; the message says why."""


def dotted(path: Tuple[str, ...]) -> str:
    return ".".join(path)


def parse_option(text: str) -> List[Override]:
    """The overrides an option value holds (empty text: none). The shape is checked here
    again; coperceive has checked the canonical form."""
    if not text:
        return []
    try:
        document = json.loads(text)
    except ValueError as exc:
        raise OverrideRefused(f"{OPTION} is not JSON ({exc})") from None
    return parse_rows(document)


def parse_rows(document: Any) -> List[Override]:
    if not isinstance(document, list):
        raise OverrideRefused(f"{OPTION} is not a list of {{path, value}} objects")
    out: List[Override] = []
    for index, item in enumerate(document):
        path = item.get("path") if isinstance(item, dict) else None
        if (
            not isinstance(path, list)
            or not path
            or not all(isinstance(key, str) and key for key in path)
            or set(item) != {"path", "value"}
        ):
            raise OverrideRefused(
                f"{OPTION} item {index + 1} is not an object with a path (a list of keys) "
                "and a value"
            )
        out.append((tuple(path), item["value"]))
    return out


def score_threshold_conflict(overrides: List[Override], score_threshold: float) -> None:
    """The option ``score_threshold`` and an override of the same value are one too many."""
    if score_threshold >= 0.0 and any(path == SCORE_THRESHOLD for path, _ in overrides):
        raise OverrideRefused(
            f"{dotted(SCORE_THRESHOLD)} is set by the option score_threshold too; give it "
            "once, as the option or as the override"
        )


def check(config: Any, overrides: List[Override]) -> List[Row]:
    """``[{path, base, value}]`` for overrides the config can take; every problem at once
    otherwise (``OverrideRefused``)."""
    if not isinstance(config, dict):
        raise OverrideRefused("the checkpoint config is not a mapping, so it has no values")
    rows: List[Row] = []
    problems: List[str] = []
    places, looped = _places(config)
    if looped and overrides:
        raise OverrideRefused(
            "the checkpoint config holds a section inside itself (a recursive YAML anchor), "
            "which config overrides cannot copy; run this checkpoint without them"
        )
    given = {path for path, _ in overrides}
    for path, value in overrides:
        problem, base = _problem(config, path, value)
        if problem is None:
            problem = _shared_problem(config, places, path, given)
        if problem is not None:
            problems.append(f"{dotted(path)} {problem}")
        else:
            rows.append({"path": list(path), "base": plain(base), "value": value})
    if problems:
        raise OverrideRefused("; ".join(problems))
    return rows


Places = Dict[int, List[Tuple[str, ...]]]


def _places(config: Dict[Any, Any]) -> Tuple[Places, bool]:
    """Every path of each section and list of ``config``, by object (a YAML anchor makes two
    places one object; ``yaml.dump`` writes one for a value the config held twice), and
    whether a section holds itself. A shared object is entered once, so the walk ends."""
    places: Places = {}
    inside: Set[int] = set()
    looped = False

    def walk(node: Any, path: Tuple[str, ...]) -> None:
        nonlocal looped
        if not isinstance(node, (dict, list, tuple)):
            return
        looped = looped or id(node) in inside
        seen = id(node) in places
        places.setdefault(id(node), []).append(path)
        if isinstance(node, dict) and not seen:
            inside.add(id(node))
            for key, item in node.items():
                if isinstance(key, str):
                    walk(item, path + (key,))
            inside.discard(id(node))

    walk(config, ())
    return places, looped


def _shared_problem(
    config: Dict[Any, Any], places: Places, path: Tuple[str, ...], given: Set[Tuple[str, ...]]
) -> Any:
    """None unless the value at ``path``, or a section on the way to it, is one object with
    other places of the file that no override names: they would keep the file's value."""
    others: List[Tuple[str, ...]] = []
    node: Any = config
    for depth, key in enumerate(path):
        node = node[key]
        rest = path[depth + 1 :]
        # Only sections and lists are in places; a live value never shares their ids.
        for place in places.get(id(node), []):
            other = place + rest
            if other != path and other not in others:
                others.append(other)
    missing = [other for other in others if other not in given]
    if not missing:
        return None
    names = ", ".join(dotted(other) for other in missing)
    return (
        f"is one value with {names} in the file (a YAML anchor); an override changes only the "
        "place it names, so override each of these places too and the config stays "
        "consistent"
    )


def _problem(config: Dict[Any, Any], path: Tuple[str, ...], value: Any) -> Tuple[Any, Any]:
    if path[-1] == _CODE_KEY:
        return "names code (a class or function the config chooses), not a value", None
    if path in _REFUSED_PATHS:
        return _REFUSED_PATHS[path], None
    if path[0] == _RECORDED_ONLY:
        return (
            "is only recorded by this plugin as what the checkpoint was trained with; it is "
            "never applied to an evaluation",
            None,
        )
    node: Any = config
    for depth, key in enumerate(path[:-1]):
        if not isinstance(node, dict) or key not in node:
            return f"cannot be set: the config has no {dotted(path[: depth + 1])}", None
        node = node[key]
    if not isinstance(node, dict):
        return f"cannot be set: {dotted(path[:-1])} is not a section of keys", None
    if path[-1] not in node:
        return (
            "names a key the config does not have; an override changes a value the config "
            "already sets",
            None,
        )
    base = node[path[-1]]
    return _fits(base, value), base


def _kind(value: Any) -> str:
    if isinstance(value, (bool, np.bool_)):
        return "true or false"
    if isinstance(value, (int, np.integer)):
        return "a whole number"
    if isinstance(value, (float, np.floating)):
        return "a number"
    if isinstance(value, str):
        return "text"
    return ""


def _fits(base: Any, value: Any) -> Any:
    """None when ``value`` can replace ``base``, else why not."""
    if isinstance(base, dict):
        return "is a section, not a value: override the values inside it"
    if base is None:
        return "is null in the config, so the kind of value it takes is not known"
    if isinstance(base, np.ndarray):
        return "is a numpy array, which the parser computes; override what it is made from"
    if isinstance(base, (list, tuple)):
        if not isinstance(value, list) or len(value) != len(base):
            return f"is a list of {len(base)} values; give a list of {len(base)} values"
        for index in range(len(base)):
            old, new = base[index], value[index]
            if not _kind(old):
                return "is a list that holds lists or sections; only flat lists are overridden"
            if not _scalar_fits(old, new):
                return f"item {index + 1} is {_kind(old)} in the config; give {_kind(old)}"
        return None
    if not _kind(base):
        return f"holds a {type(base).__name__}, which this plugin does not override"
    if not _scalar_fits(base, value):
        return f"is {_kind(base)} in the config ({plain(base)!r}); give {_kind(base)}"
    return None


def _scalar_fits(base: Any, value: Any) -> bool:
    kind = _kind(base)
    if kind == "true or false":
        return isinstance(value, bool)
    if kind == "a whole number":
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == "a number":
        return (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(float(value))
        )
    return isinstance(value, str)


def _converted(base: Any, value: Any) -> Any:
    """``value`` in the type the config holds: a number where the config has a decimal is a
    float, and a list keeps the base's list or tuple."""
    if isinstance(base, (list, tuple)):
        items = [_converted(base[index], value[index]) for index in range(len(base))]
        return tuple(items) if isinstance(base, tuple) else items
    if isinstance(base, (float, np.floating)) and not isinstance(base, (bool, np.bool_)):
        return float(value)
    return value


def _unshared(value: Any) -> Any:
    """A copy in which no two places are the same object (a YAML alias shares one)."""
    if isinstance(value, OrderedDict):  # the safe reader builds these from their own tag
        return OrderedDict((key, _unshared(item)) for key, item in value.items())
    if isinstance(value, dict):
        return {key: _unshared(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_unshared(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_unshared(item) for item in value)
    if isinstance(value, np.ndarray):
        return value.copy()
    return value


def apply(
    config: Dict[Any, Any], overrides: List[Override]
) -> Tuple[Dict[Any, Any], List[Override]]:
    """A copy of ``config`` with each override set (``check`` must have accepted them), and
    each value as set, for ``check_applied``."""
    out = _unshared(config)
    applied: List[Override] = []
    for path, value in overrides:
        node = out
        for key in path[:-1]:
            node = node[key]
        node[path[-1]] = _converted(node[path[-1]], value)
        applied.append((path, plain(node[path[-1]])))
    return out, applied


def check_applied(config: Any, applied: List[Override]) -> None:
    """After the config's parser ran: each value ``apply`` set still holds, or it is refused."""
    problems: List[str] = []
    for path, wanted in applied:
        node: Any = config
        for key in path:
            node = node.get(key) if isinstance(node, dict) else None
        if plain(node) != wanted:
            problems.append(
                f"{dotted(path)} is computed by the config's yaml_parser, which set it to "
                f"{json.dumps(plain(node))}; override the values it is computed from"
            )
    if problems:
        raise OverrideRefused("; ".join(problems))


def plain(value: Any) -> Any:
    """``value`` as JSON can hold it: tuples and arrays as lists, numpy scalars as numbers."""
    if isinstance(value, dict):
        return {str(key): plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(item) for item in value]
    if isinstance(value, np.ndarray):
        return plain(value.tolist())
    if isinstance(value, np.generic):
        return value.item()
    return value


def log_lines(rows: List[Row]) -> List[str]:
    return [
        "config override {}: {} -> {}".format(
            dotted(tuple(row["path"])), json.dumps(row["base"]), json.dumps(row["value"])
        )
        for row in rows
    ]
