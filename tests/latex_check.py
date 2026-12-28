# SPDX-License-Identifier: Apache-2.0
"""A small checker for the LaTeX of the paper export, for machines without a TeX system.

It reads what the export writes, not LaTeX in general: braces and environments that
balance, no special character without its backslash, and as many cells in each row of a
table as the table has columns.
"""

from __future__ import annotations

import re

_SPECIAL = {"#", "$", "^", "_", "~"}


def problems(text: str) -> list[str]:
    """What is wrong with ``text``; empty when nothing is."""
    found: list[str] = []
    depth = 0
    columns = 0
    open_environments: list[str] = []
    for number, line in enumerate(text.split("\n"), start=1):
        begin = re.match(r"\\begin\{(\w+)\}(?:\{(.*)\})?$", line)
        end = re.match(r"\\end\{(\w+)\}$", line)
        if begin is not None:
            open_environments.append(begin[1])
            if begin[1] == "tabular":
                columns = len(re.findall(r"[lS]", re.sub(r"\[[^]]*\]", "", begin[2] or "")))
            continue
        if end is not None:
            if not open_environments or open_environments.pop() != end[1]:
                found.append(f"line {number}: {end[1]} ends but was not open")
            continue
        cells = 1
        index = 0
        while index < len(line):
            character = line[index]
            if character == "\\":
                index += 2  # a command's name holds no special character
                continue
            if character == "%":
                break
            if character == "{":
                depth += 1
            elif character == "}":
                depth -= 1
                if depth < 0:
                    return [*found, f"line {number}: a brace closes that was not open"]
            elif character in _SPECIAL:
                found.append(f"line {number}: {character} without a backslash")
            elif character == "&":
                if depth or "tabular" not in open_environments:
                    found.append(f"line {number}: & outside a table row")
                cells += 1
            index += 1
        if line.endswith("\\\\") and cells != columns:
            found.append(f"line {number}: {cells} cells in a table of {columns} columns")
    if depth:
        found.append("a brace is open at the end")
    found.extend(f"{name} is open at the end" for name in open_environments)
    return found
