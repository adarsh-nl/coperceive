# SPDX-License-Identifier: Apache-2.0
"""One colour per agent, from the table the viewer also reads.

``agent_palette.json`` (beside this file) is the only place the colours are written:
``slots`` are the eight palette colours in slot order, ``fallback`` is the grey every
later agent shares, and ``type_order`` is the agent-type order used for slots and
legends. ``web/src/viewer/agentPalette.ts`` imports the same file, so an export and the
viewer cannot drift apart (``tests/test_agent_palette.py`` and
``web/src/viewer/agentPalette.test.ts`` both check it).

A slot is a function of a scene's whole agent set, never of the agents drawn: agents
sort by type (``type_order``; an unknown type sorts with the last one) and then by id,
integer ids numerically first and every other id after them. The first eight get slots
0 to 7 and the rest get the fallback grey. This is the rule of ``agentOrder`` and
``agentColors`` in ``agentPalette.ts``, mirrored step by step so both sides give the
same agent the same colour.

The whole public surface is five constants and two functions::

    from coperceive.agent_palette import agent_colors

    inks = agent_colors((agent.agent_id, agent.agent_type.value) for agent in scene.agents)
    inks["vehicle"]  # the colour of the first slot when "vehicle" sorts first
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from functools import cmp_to_key
from importlib.resources import files
from typing import cast

__all__ = [
    "AGENT_COLOR_MODES",
    "AGENT_FALLBACK",
    "AGENT_PALETTE",
    "AGENT_TYPE_ORDER",
    "UNKNOWN_AGENT_COLOR_MODE",
    "agent_colors",
    "agent_order",
]

# What an export can colour an agent by: its type (the figures' own type colours) or the
# agent itself (the palette below).
AGENT_COLOR_MODES: tuple[str, ...] = ("type", "agent")
# What every export answers for any other value. It names the option on both surfaces,
# because the same commands and requests also have a box-colour option (agent or class).
UNKNOWN_AGENT_COLOR_MODE = (
    "agent colours must be type or agent "
    "(--colour-by on the command line, agent_colors in a request)"
)

_HEX = re.compile(r"#[0-9A-Fa-f]{6}")
# The ids the viewer treats as integers (``/^[+-]?\d+$/``; ``\d`` is ASCII only there).
_INTEGER_ID = re.compile(r"[+-]?[0-9]+")


def _strings(value: object, name: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        raise ValueError(f"agent_palette.json: {name} must be a non-empty list of strings")
    items = cast(list[object], value)
    if not all(isinstance(item, str) for item in items):
        raise ValueError(f"agent_palette.json: {name} must be a non-empty list of strings")
    return tuple(cast(list[str], items))


def _load() -> tuple[tuple[str, ...], tuple[str, ...], str]:
    text = files("coperceive").joinpath("agent_palette.json").read_text(encoding="utf-8")
    loaded: object = json.loads(text)
    if not isinstance(loaded, dict):
        raise ValueError("agent_palette.json: the document must be an object")
    document = cast(dict[str, object], loaded)
    type_order = _strings(document.get("type_order"), "type_order")
    slots = _strings(document.get("slots"), "slots")
    fallback = document.get("fallback")
    if not isinstance(fallback, str):
        raise ValueError("agent_palette.json: fallback must be a string")
    for colour in (*slots, fallback):
        if _HEX.fullmatch(colour) is None:
            raise ValueError(f"agent_palette.json: {colour!r} is not a #RRGGBB colour")
    return type_order, slots, fallback


# Type order for slots and legends, the slot colours, and the grey after the last slot.
AGENT_TYPE_ORDER, AGENT_PALETTE, AGENT_FALLBACK = _load()


def _type_rank(agent_type: str) -> int:
    if agent_type in AGENT_TYPE_ORDER:
        return AGENT_TYPE_ORDER.index(agent_type)
    return len(AGENT_TYPE_ORDER) - 1


def _code_units(text: str) -> bytes:
    # The viewer compares ids as JavaScript strings, which order by UTF-16 code unit.
    return text.encode("utf-16-be", "surrogatepass")


def _compare_ids(left: str, right: str) -> int:
    numeric_left = _INTEGER_ID.fullmatch(left) is not None
    numeric_right = _INTEGER_ID.fullmatch(right) is not None
    if numeric_left != numeric_right:
        return -1 if numeric_left else 1
    if numeric_left:
        # float() rounds a digit string the way JavaScript's Number() does.
        delta = float(left) - float(right)
        if delta != 0:
            return -1 if delta < 0 else 1
    left_units, right_units = _code_units(left), _code_units(right)
    return -1 if left_units < right_units else 1 if left_units > right_units else 0


def _compare(left: tuple[str, str], right: tuple[str, str]) -> int:
    return _type_rank(left[1]) - _type_rank(right[1]) or _compare_ids(left[0], right[0])


def agent_order(agents: Iterable[tuple[str, str]]) -> tuple[str, ...]:
    """The agent ids in slot order, each id once.

    ``agents`` are ``(agent_id, agent_type)`` pairs of a scene's whole agent set, in any
    order. The order is also the legend order.
    """
    ordered: list[str] = []
    for agent_id, _agent_type in sorted(agents, key=cmp_to_key(_compare)):
        if agent_id not in ordered:
            ordered.append(agent_id)
    return tuple(ordered)


def agent_colors(agents: Iterable[tuple[str, str]]) -> dict[str, str]:
    """``agent_id -> "#RRGGBB"`` for a scene's whole agent set, in slot order.

    The first ``len(AGENT_PALETTE)`` agents of :func:`agent_order` get the palette
    colours; every later agent gets :data:`AGENT_FALLBACK`. Look an id that is not in
    the scene up with ``inks.get(agent_id, AGENT_FALLBACK)``.
    """
    return {
        agent_id: AGENT_PALETTE[index] if index < len(AGENT_PALETTE) else AGENT_FALLBACK
        for index, agent_id in enumerate(agent_order(agents))
    }
