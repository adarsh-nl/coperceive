# SPDX-License-Identifier: Apache-2.0
"""Module names under web/src that only letter case tells apart.

macOS and Windows file systems ignore letter case. There an import such as
``./SceneSearch`` can resolve to ``sceneSearch.ts`` when ``SceneSearch.tsx`` was meant, and the
type check stops ("has no default export"). Linux keeps the two apart, so a check on Linux alone
does not see it. This test holds that no two files in one folder of web/src would be named by
the same import path once case is ignored.
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path

WEB_SRC = Path(__file__).resolve().parents[1] / "web" / "src"
SUFFIXES = (".tsx", ".ts", ".jsx", ".js", ".mts", ".cts")


def import_path(path: Path, root: Path) -> str | None:
    """The import path that names ``path`` (its folder and name without the script suffix),
    or None for a file that an import without a suffix cannot name."""
    for suffix in SUFFIXES:
        if path.name.endswith(suffix):
            stem = path.name[: -len(suffix)]
            if stem.endswith(".d"):
                stem = stem[:-2]
            return (path.parent.relative_to(root) / stem).as_posix()
    return None


def collisions(root: Path) -> list[list[str]]:
    """Groups of import paths under ``root`` that are equal once letter case is ignored."""
    names: dict[str, set[str]] = defaultdict(set)
    for path in root.rglob("*"):
        if path.is_file():
            name = import_path(path, root)
            if name is not None:
                names[name.lower()].add(name)
    return sorted(sorted(group) for group in names.values() if len(group) > 1)


def test_the_check_finds_names_that_only_case_tells_apart(tmp_path: Path) -> None:
    folder = tmp_path / "desktop"
    folder.mkdir()
    for name in (
        "SceneSearch.tsx",
        "sceneSearch.ts",
        "sceneSearch.test.ts",
        "other.ts",
        "Other.css",
    ):
        (folder / name).write_text("", encoding="utf-8")
    assert collisions(tmp_path) == [["desktop/SceneSearch", "desktop/sceneSearch"]]


def test_no_two_web_modules_differ_only_in_letter_case() -> None:
    found = collisions(WEB_SRC)
    assert found == [], (
        "these files under web/src differ only in letter case, so on macOS and Windows one "
        f"import path names both: {found}"
    )
