# SPDX-License-Identifier: Apache-2.0
# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false
"""Validate a repro card against the schema of its ``schema_version``.

Version 1 (``repro-card.schema.json``) and version 2, the capsule
(``repro-card-v2.schema.json``), are each checked in full. A higher
``schema_version`` is an envelope only: later cards may add fields.

The checker understands the slice of JSON Schema these files use: the keywords
in ``SCHEMA_KEYWORDS``, with ``$ref`` to a place in the same file only. It
skips any other keyword, so a schema must not use one; a test walks the
version 2 file to make sure.

A version 2 document, and each of its blocks checked alone, must also be JSON all
the way down: a number that is not finite, a key that is not a string or a Python
object of another kind is a problem, because its ids are computed from JSON text.
Version 1 is checked as it always was.
"""

from __future__ import annotations

import json
import math
import re
from functools import cache
from importlib.resources import files
from pathlib import Path

from coperceive.errors import CoperceiveError

SCHEMA_NAME = "coperceive-repro-card"
#: The version ``coperceive repro export`` writes.
SCHEMA_VERSION = 1
#: The capsule: version 1 plus the experiment, run, job and results blocks.
CAPSULE_VERSION = 2
_SCHEMA_FILES = {
    SCHEMA_VERSION: "repro-card.schema.json",
    CAPSULE_VERSION: "repro-card-v2.schema.json",
}
#: Every validation keyword ``_check`` applies.
SCHEMA_KEYWORDS = frozenset(
    {
        "$ref",
        "additionalProperties",
        "anyOf",
        "const",
        "enum",
        "items",
        "maxItems",
        "maxLength",
        "maximum",
        "minItems",
        "minLength",
        "minimum",
        "pattern",
        "properties",
        "required",
        "type",
    }
)
_REF = re.compile(r"^#/(.+)$")


class ReproError(CoperceiveError):
    """A repro card could not be built or does not check out."""


def _schema_file(version: int) -> str:
    name = _SCHEMA_FILES.get(version)
    if name is None:
        known = ", ".join(str(number) for number in sorted(_SCHEMA_FILES))
        raise ReproError(
            f"There is no repro card schema for version {version}. "
            f"This coperceive has schemas for versions {known}; pass one of them."
        )
    return name


def schema_text(version: int = SCHEMA_VERSION) -> str:
    """The schema of ``version`` shipped with this package (the same file as ``docs/spec``)."""
    return files("coperceive.repro").joinpath(_schema_file(version)).read_text(encoding="utf-8")


def load_schema(version: int = SCHEMA_VERSION) -> dict[str, object]:
    loaded: object = json.loads(schema_text(version))
    if not isinstance(loaded, dict):
        raise ReproError("The repro card schema is not a JSON object.")
    return {str(key): value for key, value in loaded.items()}


@cache
def _schema(version: int) -> dict[str, object]:
    """The parsed schema of ``version``, read once for the process. A planner asks it several
    times for one job spec and a sweep plans once per cell. It is never handed out:
    ``load_schema`` gives every caller a copy of its own."""
    return load_schema(version)


def repo_schema_path(version: int = SCHEMA_VERSION) -> Path:
    return Path(__file__).resolve().parents[2] / "docs" / "spec" / _schema_file(version)


def validate_card(instance: object, schema: dict[str, object] | None = None) -> list[str]:
    """Problems that stop a version 1 or version 2 card. Empty means the schema accepts it.

    Each of the two versions is checked against its own schema; ``schema``
    replaces that file. A ``schema_version`` above 2 returns no schema problems
    beyond the envelope. Callers still scan the document for secrets and
    absolute paths.
    """
    version = _schema_version(instance)
    if version is None:
        return ["schema_version is missing or not an integer"]
    if version > CAPSULE_VERSION:
        problems: list[str] = []
        if not isinstance(instance, dict) or instance.get("schema") != SCHEMA_NAME:
            problems.append(f"schema must be {SCHEMA_NAME!r}")
        return problems
    if version < SCHEMA_VERSION:
        return [f"schema_version {version} is older than {SCHEMA_VERSION}"]
    root = _schema(version) if schema is None else schema
    problems = _check(instance, root, root, "$")
    if version == CAPSULE_VERSION:
        return _with_json_problems(instance, problems)
    return problems


def validate_experiment(instance: object) -> list[str]:
    """Problems in a standalone ``experiment`` block of a version 2 card."""
    return _check_block(instance, "experiment")


def validate_run(instance: object) -> list[str]:
    """Problems in a standalone ``run`` block of a version 2 card."""
    return _check_block(instance, "run")


def validate_job(instance: object) -> list[str]:
    """Problems in a standalone job spec: the ``job`` block of a version 2 card.

    Inside a card ``job`` may be ``null`` (no job was recorded). A job spec on its
    own has to be an object, so ``None`` is refused here.
    """
    if instance is None:
        return [
            "$: the job spec is null. Only the job field of a card may be null; "
            "a job spec on its own must be the job object."
        ]
    return _check_block(instance, "job")


def validate_results(instance: object) -> list[str]:
    """Problems in a standalone ``results`` block of a version 2 card."""
    return _check_block(instance, "results")


def fits(instance: object, definition: str) -> bool:
    """Whether ``instance`` fits one named definition of the version 2 schema, for example
    ``name`` (a file name) or ``label`` (free text). A writer asks this instead of keeping
    a second copy of a string rule."""
    return not _check_block(instance, definition)


def rule_text(pattern: str) -> str | None:
    """The description of the named string rule of the version 2 schema that has ``pattern``,
    for example the rule for free text. ``None`` for a pattern no named rule describes. A
    writer uses it to say why a value was refused, in the schema's own words."""
    definitions = _schema(CAPSULE_VERSION).get("$defs")
    for definition in definitions.values() if isinstance(definitions, dict) else ():
        if isinstance(definition, dict) and definition.get("pattern") == pattern:
            description = definition.get("description")
            if isinstance(description, str):
                return description
    return None


def _check_block(instance: object, name: str) -> list[str]:
    root = _schema(CAPSULE_VERSION)
    problems = _check(instance, {"$ref": f"#/$defs/{name}"}, root, "$")
    return _with_json_problems(instance, problems)


def _with_json_problems(instance: object, problems: list[str]) -> list[str]:
    """``problems`` after the values of ``instance`` that are not JSON at all, each once."""
    return list(dict.fromkeys([*_json_problems(instance, "$"), *problems]))


def _json_problems(instance: object, path: str) -> list[str]:
    """Values a version 2 document cannot hold because JSON cannot: a number that is not
    finite (Python would write ``NaN`` or ``Infinity``, which no other reader accepts), a
    key that is not a string, or an object of another kind. The ids are computed from JSON
    text, so such a value has no id. The schema keywords cannot say this."""
    if instance is None or isinstance(instance, (str, bool, int)):
        return []
    if isinstance(instance, float):
        if math.isfinite(instance):
            return []
        return [f"{path}: is {instance!r}, which is not a finite number and so not JSON"]
    if isinstance(instance, list):
        return [
            problem
            for index, item in enumerate(instance)
            for problem in _json_problems(item, f"{path}[{index}]")
        ]
    if isinstance(instance, dict):
        problems: list[str] = []
        for key, value in instance.items():
            if isinstance(key, str):
                problems.extend(_json_problems(value, f"{path}.{key}"))
            else:
                problems.append(f"{path}: key is not a string")
        return problems
    return [f"{path}: is not a JSON value ({type(instance).__name__})"]


def _schema_version(instance: object) -> int | None:
    if not isinstance(instance, dict):
        return None
    version = instance.get("schema_version")
    if type(version) is int:
        return version
    return None


def _resolve(node: object, root: dict[str, object]) -> dict[str, object]:
    if not isinstance(node, dict):
        raise ReproError("schema node is not an object")
    ref = node.get("$ref")
    if not isinstance(ref, str):
        return {str(key): value for key, value in node.items()}
    match = _REF.match(ref)
    if match is None:
        raise ReproError(f"unsupported schema $ref {ref!r}")
    cursor: object = root
    for part in match.group(1).split("/"):
        if not isinstance(cursor, dict) or part not in cursor:
            raise ReproError(f"schema $ref {ref!r} does not resolve")
        cursor = cursor[part]
    if not isinstance(cursor, dict):
        raise ReproError(f"schema $ref {ref!r} is not an object")
    return {str(key): value for key, value in cursor.items()}


def _check(instance: object, node: object, root: dict[str, object], path: str) -> list[str]:
    schema = _resolve(node, root)
    if "anyOf" in schema:
        options = schema["anyOf"]
        if not isinstance(options, list) or not options:
            return [f"{path}: schema anyOf is empty"]
        best: list[str] | None = None
        for option in options:
            problems = _check(instance, option, root, path)
            if not problems:
                return []
            if best is None or len(problems) < len(best):
                best = problems
        return best or [f"{path}: matches no alternative"]
    problems: list[str] = []
    if "const" in schema and instance != schema["const"]:
        problems.append(f"{path}: expected {schema['const']!r}")
    if "enum" in schema:
        allowed = schema["enum"]
        if not isinstance(allowed, list) or instance not in allowed:
            problems.append(f"{path}: value is not one of the allowed names")
    expected = schema.get("type")
    if expected is not None and not _type_ok(instance, expected):
        problems.append(f"{path}: unexpected type")
        return problems
    if isinstance(instance, str):
        pattern = schema.get("pattern")
        if isinstance(pattern, str) and re.search(pattern, instance) is None:
            problems.append(f"{path}: does not match {pattern}")
        min_length = schema.get("minLength")
        if type(min_length) is int and len(instance) < min_length:
            problems.append(f"{path}: is too short")
        max_length = schema.get("maxLength")
        if type(max_length) is int and len(instance) > max_length:
            problems.append(f"{path}: is longer than {max_length} characters")
    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        minimum = schema.get("minimum")
        if isinstance(minimum, (int, float)) and instance < minimum:
            problems.append(f"{path}: is below {minimum}")
        maximum = schema.get("maximum")
        if isinstance(maximum, (int, float)) and instance > maximum:
            problems.append(f"{path}: is above {maximum}")
    if isinstance(instance, dict):
        problems.extend(_check_object(instance, schema, root, path))
    if isinstance(instance, list):
        min_items = schema.get("minItems")
        if type(min_items) is int and len(instance) < min_items:
            problems.append(f"{path}: has fewer than {min_items} items")
        max_items = schema.get("maxItems")
        if type(max_items) is int and len(instance) > max_items:
            problems.append(f"{path}: has more than {max_items} items")
        item_schema = schema.get("items")
        if item_schema is not None:
            for index, item in enumerate(instance):
                problems.extend(_check(item, item_schema, root, f"{path}[{index}]"))
    return problems


def _check_object(
    instance: dict[object, object],
    schema: dict[str, object],
    root: dict[str, object],
    path: str,
) -> list[str]:
    problems: list[str] = []
    required = schema.get("required", [])
    if isinstance(required, list):
        for name in required:
            if isinstance(name, str) and name not in instance:
                problems.append(f"{path}.{name}: is required")
    properties = schema.get("properties", {})
    if not isinstance(properties, dict):
        properties = {}
    additional = schema.get("additionalProperties", True)
    for key, value in instance.items():
        if not isinstance(key, str):
            problems.append(f"{path}: key is not a string")
            continue
        if key in properties:
            problems.extend(_check(value, properties[key], root, f"{path}.{key}"))
            continue
        if additional is False:
            problems.append(f"{path}.{key}: is not part of the repro card")
        elif isinstance(additional, dict):
            problems.extend(_check(value, additional, root, f"{path}.{key}"))
    return problems


def _type_ok(instance: object, expected: object) -> bool:
    names = [expected] if isinstance(expected, str) else expected
    if not isinstance(names, list):
        return False
    for name in names:
        if name == "object" and isinstance(instance, dict):
            return True
        if name == "array" and isinstance(instance, list):
            return True
        if name == "string" and isinstance(instance, str):
            return True
        if name == "boolean" and type(instance) is bool:
            return True
        if name == "integer" and type(instance) is int:
            return True
        if name == "number" and type(instance) in (int, float):
            return True
        if name == "null" and instance is None:
            return True
    return False
