# SPDX-License-Identifier: Apache-2.0
"""The agent palette has one source, and the exports order agents the way the viewer does.

``coperceive/agent_palette.json`` is the only place the colours are written. The Python
reader and ``web/src/viewer/agentPalette.ts`` both read it; neither may spell a colour
out. ``tests/fixtures/agent_palette/vectors.json`` holds agent sets with the expected
slot order and slots. This file checks the Python side against it and
``web/src/viewer/agentPalette.test.ts`` checks the viewer against the same file.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import cast

import pytest
from coperceive.agent_palette import (
    AGENT_COLOR_MODES,
    AGENT_FALLBACK,
    AGENT_PALETTE,
    AGENT_TYPE_ORDER,
    agent_colors,
    agent_order,
)
from coperceive.cli import build_parser

_ROOT = Path(__file__).resolve().parents[1]
_JSON = _ROOT / "coperceive" / "agent_palette.json"
_VECTORS = _ROOT / "tests" / "fixtures" / "agent_palette" / "vectors.json"
_HEX = re.compile(r"#[0-9A-Fa-f]{6}\b")

# The figure backgrounds that data is drawn on (the axes face of each theme), the light
# theme's text colour (used as the dark edge), and the WCAG 1.4.11 minimum for graphics.
LIGHT_AXES = "#fffcf7"
DARK_AXES = "#0e100d"
LIGHT_TEXT = "#1c1f1a"
MINIMUM = 3.0


def _document() -> dict[str, object]:
    return cast(dict[str, object], json.loads(_JSON.read_text(encoding="utf-8")))


def _cases() -> list[dict[str, object]]:
    loaded = cast(dict[str, object], json.loads(_VECTORS.read_text(encoding="utf-8")))
    return cast(list[dict[str, object]], loaded["cases"])


def _pairs(case: dict[str, object]) -> list[tuple[str, str]]:
    agents = cast(list[dict[str, str]], case["agents"])
    return [(agent["agent_id"], agent["agent_type"]) for agent in agents]


def luminance(colour: str) -> float:
    """WCAG 2 relative luminance of ``#rrggbb``."""

    def channel(offset: int) -> float:
        value = int(colour[offset : offset + 2], 16) / 255.0
        return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4

    return 0.2126 * channel(1) + 0.7152 * channel(3) + 0.0722 * channel(5)


def contrast(first: str, second: str) -> float:
    """WCAG 2 contrast ratio of two ``#rrggbb`` colours, from 1 to 21."""
    lighter, darker = sorted((luminance(first), luminance(second)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


def test_the_python_palette_is_exactly_the_json_file() -> None:
    document = _document()
    assert set(document) == {"type_order", "slots", "fallback"}
    assert list(AGENT_PALETTE) == document["slots"]
    assert AGENT_FALLBACK == document["fallback"]
    assert list(AGENT_TYPE_ORDER) == document["type_order"]
    assert len(AGENT_PALETTE) == 8
    assert len(set(AGENT_PALETTE)) == 8
    assert AGENT_FALLBACK not in AGENT_PALETTE
    for colour in (*AGENT_PALETTE, AGENT_FALLBACK):
        assert _HEX.fullmatch(colour), colour
    assert AGENT_TYPE_ORDER == ("vehicle", "uav", "infrastructure", "other")


@pytest.mark.parametrize(
    "source", ["coperceive/agent_palette.py", "web/src/viewer/agentPalette.ts"]
)
def test_neither_reader_spells_a_colour_out(source: str) -> None:
    text = (_ROOT / source).read_text(encoding="utf-8")
    assert _HEX.findall(text) == [], f"{source} must take its colours from agent_palette.json"
    assert "agent_palette.json" in text


def test_the_viewer_module_imports_the_json_it_ships_with() -> None:
    text = (_ROOT / "web/src/viewer/agentPalette.ts").read_text(encoding="utf-8")
    found = re.search(r'^import palette from "([^"]+)";$', text, flags=re.MULTILINE)
    assert found is not None
    target = (_ROOT / "web/src/viewer" / found.group(1)).resolve()
    assert target == _JSON.resolve()
    for name in ("palette.slots", "palette.fallback", "palette.type_order"):
        assert name in text


@pytest.mark.parametrize("case", _cases(), ids=[str(case["name"]) for case in _cases()])
def test_shared_vectors_give_the_slot_order_and_the_colours(case: dict[str, object]) -> None:
    pairs = _pairs(case)
    slots = cast(dict[str, int | None], case["slots"])
    document = _document()
    palette = cast(list[str], document["slots"])
    expected = {
        agent_id: cast(str, document["fallback"]) if slot is None else palette[slot]
        for agent_id, slot in slots.items()
    }
    assert list(agent_order(pairs)) == case["order"]
    assert agent_colors(pairs) == expected
    assert list(agent_colors(pairs)) == case["order"], "the table is in slot order"
    # The same agent set in another order gives the same answers.
    assert agent_colors(reversed(pairs)) == expected
    assert list(agent_order(sorted(pairs))) == case["order"]


def test_the_vectors_cover_the_cases_the_two_languages_could_disagree_on() -> None:
    names = " ".join(str(case["name"]) for case in _cases())
    for word in ("grey", "repeated", "only look like integers", "UTF-16", "unknown type"):
        assert word in names


def test_an_empty_agent_set_has_no_colours() -> None:
    assert agent_order([]) == ()
    assert agent_colors([]) == {}


def test_every_palette_colour_reads_on_the_dark_figure_background() -> None:
    for colour in (*AGENT_PALETTE, AGENT_FALLBACK):
        ratio = contrast(colour, DARK_AXES)
        assert ratio >= MINIMUM, f"{colour} on {DARK_AXES} is {ratio:.2f}:1"


def test_light_palette_colours_fail_on_the_light_background_and_the_edge_fixes_it() -> None:
    """Why agent-coloured lines, filled boxes and lidar points get a dark edge on the light theme.

    The palette was chosen for the viewer's dark canvas. On the light figure background
    yellow, sky blue, orange, reddish purple and light grey are below 3:1 (1.29, 2.25,
    2.20, 2.99 and 1.70 to one), so colour alone would not show them; the edge is the
    light theme's text colour, which is above 3:1 against the background and against
    each of those colours.
    """
    ratios = {colour: contrast(colour, LIGHT_AXES) for colour in (*AGENT_PALETTE, AGENT_FALLBACK)}
    print("contrast on", LIGHT_AXES, {colour: round(ratio, 2) for colour, ratio in ratios.items()})
    low = {AGENT_PALETTE.index(colour) for colour in AGENT_PALETTE if ratios[colour] < MINIMUM}
    assert low == {0, 3, 4, 6, 7}, low
    assert ratios[AGENT_FALLBACK] >= MINIMUM
    assert contrast(LIGHT_TEXT, LIGHT_AXES) >= MINIMUM
    for colour in AGENT_PALETTE:
        if ratios[colour] < MINIMUM:
            edge = contrast(LIGHT_TEXT, colour)
            assert edge >= MINIMUM, f"edge on {colour} is {edge:.2f}:1"


def test_the_cli_offers_exactly_the_palette_modes() -> None:
    assert AGENT_COLOR_MODES == ("type", "agent")
    parser = build_parser("export")
    for mode in AGENT_COLOR_MODES:
        argv = ["export", "bev", "scene", "--out", "x.svg", "--colour-by", mode]
        assert parser.parse_args(argv).agent_colors == mode
