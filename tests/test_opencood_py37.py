# SPDX-License-Identifier: Apache-2.0
"""The OpenCOOD plugin must run on Python 3.7.

The worker runs in the user's own OpenCOOD environment, and the official one is Python 3.7
(torch 1.12). Nothing enforces ``requires-python`` there, because the worker runs as a script.
An evaluation once failed on every frame with "'type' object is not subscriptable":
``cast(dict[str, object], ...)`` evaluates ``dict[...]`` at run time, which needs Python 3.9.
``from __future__ import annotations`` only defers annotations, not other expressions.

This test parses the plugin on whatever Python runs the suite and fails on:

- syntax newer than 3.7 (``ast.parse(..., feature_version=(3, 7))``: walrus,
  positional-only parameters, ``match`` and so on);
- a subscripted builtin or ``collections.abc`` type outside an annotation
  (``dict[str, X]``, ``Callable[..., X]``), which is evaluated at run time;
- ``X | Y`` between types outside an annotation (3.10);
- standard-library names added after 3.7 that the plugin might reach for, unless the
  import sits in ``try: ... except ImportError`` with a fallback.

The CI job ``opencood-py37`` also imports every plugin module under a real Python 3.7.
"""

from __future__ import annotations

import ast
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PLUGIN = REPO / "plugins" / "opencood" / "coperceive_opencood_model"

BUILTIN_GENERICS = {"list", "dict", "tuple", "set", "frozenset", "type"}
TYPE_NAMES = BUILTIN_GENERICS | {"int", "float", "str", "bytes", "bool", "object", "None"}

# Names that do not exist on 3.7, as (module, name). Not exhaustive: the CI import under a
# real 3.7 covers import-time names; this list catches the common ones used inside functions.
POST_37_IMPORTS = {
    ("typing", "Literal"),
    ("typing", "Protocol"),
    ("typing", "TypedDict"),
    ("typing", "Final"),
    ("typing", "final"),
    ("typing", "runtime_checkable"),
    ("typing", "Annotated"),
    ("typing", "TypeAlias"),
    ("typing", "ParamSpec"),
    ("typing", "Self"),
    ("functools", "cached_property"),
    ("functools", "cache"),
    ("importlib", "metadata"),
}
POST_37_MODULES = {"importlib.metadata", "zoneinfo", "graphlib", "tomllib"}
POST_37_ATTRS = {
    ("math", "prod"),
    ("math", "dist"),
    ("math", "isqrt"),
    ("math", "comb"),
    ("math", "perm"),
    ("shlex", "join"),
}
POST_37_METHODS = {"removeprefix", "removesuffix", "is_relative_to", "with_stem"}


def _annotation_nodes(tree: ast.AST) -> set[int]:
    """ids of every node inside an annotation, which 3.7 never evaluates here."""
    roots: list[ast.AST] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            a = node.args
            params = a.posonlyargs + a.args + a.kwonlyargs + [a.vararg, a.kwarg]
            roots += [p.annotation for p in params if p is not None and p.annotation]
            if node.returns:
                roots.append(node.returns)
        elif isinstance(node, ast.AnnAssign):
            roots.append(node.annotation)
    return {id(sub) for root in roots for sub in ast.walk(root)}


def _guarded_imports(tree: ast.AST) -> set[int]:
    """ids of imports inside ``try: ... except ImportError``, which fall back on 3.7."""
    guards = {"ImportError", "ModuleNotFoundError"}
    ids: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Try):
            continue
        caught: set[str] = set()
        for handler in node.handlers:
            kinds = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
            caught |= {k.id for k in kinds if isinstance(k, ast.Name)}
        if caught & guards:
            ids |= {id(sub) for stmt in node.body for sub in ast.walk(stmt)}
    return ids


def _abc_names(tree: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module in {"collections.abc", "collections"}:
            names |= {alias.asname or alias.name for alias in node.names}
    return names


def _is_type_expr(node: ast.AST, generics: set[str]) -> bool:
    if isinstance(node, ast.Constant) and node.value is None:
        return True
    if isinstance(node, ast.Name):
        return node.id in TYPE_NAMES or node.id in generics
    if isinstance(node, ast.Subscript):
        return _is_type_expr(node.value, generics)
    return False


def problems_in(source: str, name: str) -> list[str]:
    """Return one line per construct in ``source`` that fails on Python 3.7."""
    try:
        tree = ast.parse(source, name, feature_version=(3, 7))
    except SyntaxError as exc:
        return [f"{name}:{exc.lineno}: syntax newer than Python 3.7: {exc.msg}"]
    in_annotation = _annotation_nodes(tree)
    guarded = _guarded_imports(tree)
    generics = BUILTIN_GENERICS | _abc_names(tree)
    found: list[str] = []
    for node in ast.walk(tree):
        where = f"{name}:{getattr(node, 'lineno', '?')}"
        if id(node) in in_annotation:
            continue
        if (
            isinstance(node, ast.Subscript)
            and isinstance(node.value, ast.Name)
            and node.value.id in generics
        ):
            found.append(f"{where}: {ast.unparse(node)} is evaluated at run time (needs 3.9)")
        elif (
            isinstance(node, ast.BinOp)
            and isinstance(node.op, ast.BitOr)
            and _is_type_expr(node.left, generics)
            and _is_type_expr(node.right, generics)
        ):
            found.append(f"{where}: {ast.unparse(node)} is a runtime union (needs 3.10)")
        elif isinstance(node, (ast.Import, ast.ImportFrom)) and id(node) in guarded:
            continue
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if (node.module, alias.name) in POST_37_IMPORTS or node.module in POST_37_MODULES:
                    found.append(f"{where}: from {node.module} import {alias.name} (not in 3.7)")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in POST_37_MODULES:
                    found.append(f"{where}: import {alias.name} (not in 3.7)")
        elif isinstance(node, ast.Attribute):
            base = node.value
            if isinstance(base, ast.Name) and (base.id, node.attr) in POST_37_ATTRS:
                found.append(f"{where}: {base.id}.{node.attr} (not in 3.7)")
            elif node.attr in POST_37_METHODS:
                found.append(f"{where}: .{node.attr}() (not in 3.7)")
            elif isinstance(base, ast.Name) and (base.id, node.attr) in POST_37_IMPORTS:
                found.append(f"{where}: {base.id}.{node.attr} (not in 3.7)")
    return found


def test_the_opencood_plugin_has_nothing_that_fails_on_python_37() -> None:
    files = sorted(PLUGIN.rglob("*.py"))
    assert files, f"no plugin sources under {PLUGIN}"
    found: list[str] = []
    for path in files:
        found += problems_in(path.read_text(encoding="utf-8"), str(path.relative_to(REPO)))
    assert not found, (
        "The OpenCOOD plugin runs in the user's OpenCOOD environment, which may be "
        "Python 3.7. Use typing.Dict/List/Tuple where a type is evaluated at run time.\n"
        + "\n".join(found)
    )


def test_the_check_catches_each_kind_of_37_failure() -> None:
    def bad(src: str) -> bool:
        return bool(problems_in(src, "a.py"))

    # The line that broke the CoBEVT evaluation.
    assert bad("from typing import cast\nb = cast(dict[str, object], {})\n")
    assert bad("x = list[int]\n")
    assert bad("from collections.abc import Callable\nF = Callable[[int], int]\n")
    assert bad("Alias = int | None\n")
    assert bad("if (n := 3):\n    pass\n")
    assert bad("def f(a, /, b):\n    pass\n")
    assert bad("from typing import Literal\n")
    assert bad("import importlib.metadata\n")
    assert bad("try:\n    from importlib import metadata\nexcept ValueError:\n    pass\n")
    assert bad("import math\nmath.prod([1, 2])\n")
    assert bad("s = 'ab'.removeprefix('a')\n")


def test_the_check_allows_what_37_runs() -> None:
    def ok(src: str) -> bool:
        return not problems_in(src, "a.py")

    assert ok("from typing import Dict, cast\nb = cast(Dict[str, object], {})\n")
    assert ok("from __future__ import annotations\ndef f(x: dict[str, int]) -> list[int]: ...\n")
    assert ok("from __future__ import annotations\ny: dict[str, int] | None = None\n")
    assert ok("from __future__ import annotations\ndef f(a: int | None = None) -> None: ...\n")
    assert ok("flags = 1 | 2\nmask = a | b\n")
    guarded = "try:\n    from importlib import metadata\nexcept ImportError:\n    metadata = None\n"
    assert ok(guarded)
    assert ok("items = d['key']\nrow = table[0]\n")
