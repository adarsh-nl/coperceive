# SPDX-License-Identifier: Apache-2.0
"""How text, file names and web addresses are written into the LaTeX of a paper export."""

from __future__ import annotations

import re
from urllib.parse import quote

#: Characters an address may hold as they are, besides letters and digits.
_ADDRESS_PLAIN = frozenset("-./:!*'(),;=@+")
#: Characters an address keeps behind a backslash: hyperref reads each as the character
#: itself, also where the link stands in the argument of another command or in a table cell.
_ADDRESS_ESCAPED = frozenset("%#&_~")


def tex_text(value: str) -> str:
    """``value`` as one braced LaTeX group in which no character is a command."""
    pieces: list[str] = []
    for character in value:
        if character == "\\":
            pieces.append("\\textbackslash{}")
        elif character in "%&_#${}":
            pieces.append("\\" + character)
        elif character == "~":
            pieces.append("\\textasciitilde{}")
        elif character == "^":
            pieces.append("\\textasciicircum{}")
        else:
            pieces.append(character)
    return "{" + "".join(pieces) + "}"


def tex_line(value: str) -> str:
    """``value`` escaped as :func:`tex_text` does, without the braces and on one line: a line
    break or another control character is written as a space (an empty line inside a table
    is an error in LaTeX)."""
    return tex_text(re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", value))[1:-1]


def tex_url(address: str) -> str:
    """``address`` as the first argument of hyperref's ``\\href``.

    ``%``, ``#``, ``&``, ``_`` and ``~`` go behind a backslash. Every other character that an
    address may not hold as it is (a brace, a backslash, a space, ``$``, ``^``, any
    character outside ASCII) is percent-encoded, so nothing in it can end the argument or
    start a command.
    """
    pieces: list[str] = []
    for character in address:
        plain = character.isascii() and character.isalnum()
        if plain or character in _ADDRESS_PLAIN:
            pieces.append(character)
        elif character in _ADDRESS_ESCAPED:
            pieces.append("\\" + character)
        else:
            pieces.append(quote(character, safe="", errors="replace").replace("%", "\\%"))
    return "".join(pieces)


def tex_code(value: str) -> str:
    """A run id, a file name or a hash in the typewriter font, with places where a line may
    break: after each character that is not a letter or a digit, and after every eighth
    without one. A break adds no hyphen, so the text can be copied as it is, and it keeps
    LaTeX from joining two characters into another one (``--`` into a dash)."""
    pieces: list[str] = []
    run = 0
    for index, character in enumerate(value):
        pieces.append(tex_line(character))
        run = run + 1 if character.isalnum() else 0
        if index + 1 < len(value) and (run == 0 or run == 8):
            pieces.append("\\allowbreak{}")
            run = 0
    return "\\texttt{" + "".join(pieces) + "}"
