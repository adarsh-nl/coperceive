"""The app's experiment builder and Python write the same text for a version 2 fault spec.

``src-tauri/src/experiment_plan.rs`` writes a fault spec's canonical text itself. The plan
parity case ``experiment_fault_v2`` names an agent id without a double quote or a non-ASCII
letter, because a job spec cannot hold the backslash that their escapes need. This test keeps
the agreement on those escapes checked: it reads the Rust tests' agent id and expected text
and asks Python to read that text back and write it again.
"""

from __future__ import annotations

import re
from pathlib import Path

from coperceive.robustness.spec import load_perturbation

ROOT = Path(__file__).resolve().parents[1]
_SIMPLE_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "0": "\0", '"': '"', "\\": "\\", "'": "'"}


def _rust_string(body: str) -> str:
    """The value of a Rust string literal's body (the escapes the Rust source uses)."""
    out: list[str] = []
    i = 0
    while i < len(body):
        char = body[i]
        if char != "\\":
            out.append(char)
            i += 1
            continue
        escape = body[i + 1]
        if escape == "\n":
            # A line continuation: the newline and the next line's leading whitespace go.
            i += 2
            while i < len(body) and body[i] in " \t\n":
                i += 1
        elif escape == "u":
            end = body.index("}", i)
            out.append(chr(int(body[i + 3 : end], 16)))
            i = end + 1
        else:
            out.append(_SIMPLE_ESCAPES[escape])
            i += 2
    return "".join(out)


def _constant(source: str, name: str) -> str:
    match = re.search(rf'const {name}: &str = "((?:[^"\\]|\\.)*)";', source, re.S)
    assert match, f"{name} not found in experiment_plan.rs"
    return _rust_string(match.group(1))


def test_the_apps_fault_text_for_a_hostile_agent_id_is_pythons_canonical_text() -> None:
    source = (ROOT / "src-tauri" / "src" / "experiment_plan.rs").read_text(encoding="utf-8")
    agent = _constant(source, "AGENT")
    text = _constant(source, "FAULT_TEXT")
    # The id still carries what the escapes are about.
    assert '"' in agent and any(ord(char) > 127 for char in agent)
    spec = load_perturbation(text)
    assert [agent_id for agent_id, _ in spec.agents] == [agent]
    assert spec.canonical() == text
