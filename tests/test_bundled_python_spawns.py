# SPDX-License-Identifier: Apache-2.0
"""Every spawn of the bundled Python goes through ``platform::python_command``.

On the Linux AppImage, linuxdeploy's ``AppRun.wrapped`` exports ``PYTHONHOME`` and
``PYTHONPATH`` into the app's environment. A child Python that inherits them looks for its
standard library in the wrong place and dies with "No module named 'encodings'".
``platform::python_command`` strips both, so any spawn that bypasses it breaks on the
AppImage again. This test fails when a new direct spawn appears outside ``src/platform/``.

The rule, for ``src-tauri/src/**/*.rs`` outside ``src/platform/``:

- ``Command::new(...)`` and ``create_command(...)`` must name their program as a string
  literal, such as ``"/bin/sh"`` or ``"ssh"``. A variable could hold the bundled interpreter.
- Neither may name a Python at all.
- A spawn that is not the bundled interpreter may opt out with a comment on the line before
  it: ``// spawn-guard: allowed (<reason>)``.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src-tauri" / "src"
PLATFORM = SRC / "platform"
MARKER = "spawn-guard: allowed ("

SPAWN = re.compile(r"\b(Command::new|create_command|console_command)\s*\(\s*(.*?)\s*\)", re.DOTALL)
PYTHON_NAME = re.compile(r"py", re.IGNORECASE)


def _is_string_literal(arg: str) -> bool:
    return arg.startswith('"') or re.match(r'r#*"', arg) is not None


def violations_in(text: str, name: str) -> list[str]:
    """Return one line per forbidden spawn in ``text`` (the source of file ``name``)."""
    lines = text.splitlines()
    found: list[str] = []
    for match in SPAWN.finditer(text):
        line_no = text.count("\n", 0, match.start()) + 1
        line = lines[line_no - 1]
        if line.lstrip().startswith("//"):
            continue
        previous = next(
            (lines[i].strip() for i in range(line_no - 2, -1, -1) if lines[i].strip()),
            "",
        )
        if previous.startswith("//") and MARKER in previous:
            continue
        call, arg = match.group(1), match.group(2)
        if PYTHON_NAME.search(arg):
            found.append(f"{name}:{line_no}: {call}({arg}) names a Python")
        elif not _is_string_literal(arg):
            found.append(f"{name}:{line_no}: {call}({arg}) takes a variable program")
    return found


def test_no_direct_spawn_of_the_bundled_python_outside_platform() -> None:
    files = sorted(p for p in SRC.rglob("*.rs") if PLATFORM not in p.parents)
    assert files, f"no Rust sources under {SRC}"
    found: list[str] = []
    for path in files:
        found += violations_in(path.read_text(encoding="utf-8"), str(path.relative_to(REPO)))
    assert not found, (
        "Spawn the bundled Python with platform::python_command, which strips the "
        "PYTHONHOME/PYTHONPATH the AppImage wrapper exports. If this spawn is not the "
        f"bundled interpreter, add `// {MARKER}<reason>)` on the line before it.\n"
        + "\n".join(found)
    )


def test_python_command_strips_the_appimage_python_environment() -> None:
    source = (PLATFORM / "mod.rs").read_text(encoding="utf-8")
    body = source.split("pub fn python_command(", 1)[1].split("\n}\n", 1)[0]
    assert 'env_remove("PYTHONHOME")' in body
    assert 'env_remove("PYTHONPATH")' in body


def test_the_guard_catches_each_kind_of_direct_spawn() -> None:
    assert violations_in("let o = std::process::Command::new(python)\n    .output();", "a.rs")
    assert violations_in("let o = Command::new(\n    &python_bin,\n);", "a.rs")
    assert violations_in('let o = Command::new("python3").output();', "a.rs")
    assert violations_in("let c = crate::platform::create_command(py);", "a.rs")
    assert violations_in("let c = tokio::process::Command::new(interp);", "a.rs")
    assert violations_in("let c = crate::platform::create_command(interp.to_str()?);", "a.rs")
    assert violations_in("let c = crate::platform::console_command(py);", "a.rs")
    assert violations_in('let c = crate::platform::console_command("python3");', "a.rs")


def test_the_guard_allows_literals_markers_and_comments() -> None:
    assert not violations_in('let o = std::process::Command::new("/bin/sh").arg("-c");', "a.rs")
    assert not violations_in('let o = crate::platform::create_command("ssh");', "a.rs")
    marked = "// spawn-guard: allowed (the ssh binary)\nlet c = create_command(&self.ssh_bin);"
    assert not violations_in(marked, "a.rs")
    assert not violations_in("// let o = Command::new(python);", "a.rs")
    allowed = "// spawn-guard: allowed (system python3 mock)\nlet c = Command::new(python);"
    assert not violations_in(allowed, "a.rs")
    unexplained = "// spawn-guard\nlet c = Command::new(python);"
    assert violations_in(unexplained, "a.rs")


def test_main_clears_the_appimage_python_env_before_anything_else() -> None:
    """The process-wide strip must run while main() is still single-threaded."""
    source = (SRC / "main.rs").read_text(encoding="utf-8")
    body = source.split("\nfn main() {\n", 1)[1]
    first = next(
        line.strip()
        for line in body.splitlines()
        if line.strip() and not line.strip().startswith("//")
    )
    assert first == "let cleared = platform::clear_appimage_python_env();", first
