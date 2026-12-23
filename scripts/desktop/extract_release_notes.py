#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Extract a version's release notes from CHANGELOG.md for latest.json (G19).

Reads ``## [<version>] - <date>`` from a Keep a Changelog file, rejects
``[Unreleased]`` or missing/empty sections, and enforces a character cap with
a link to the full GitHub release notes when truncated.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

MAX_NOTES_CHARS = 1500
DEFAULT_REPO = "adarsh-nl/coperceive"
SECTION_HEADING = re.compile(r"^##\s+\[([^\]]+)\](?:\s*-\s*(\S+))?\s*$")


def extract_release_notes(
    changelog_text: str,
    version_or_tag: str,
    *,
    repo: str = DEFAULT_REPO,
    max_chars: int = MAX_NOTES_CHARS,
) -> str:
    """Return the trimmed notes body for ``version_or_tag``.

    Raises ``ValueError`` if ``version_or_tag`` is ``Unreleased`` or if no
    matching non-empty ``## [<version>] - <date>`` section exists.
    """
    version = version_or_tag.strip()
    if version.startswith("v"):
        version = version[1:]
    if not version or version.lower() == "unreleased":
        raise ValueError("Refusing to extract release notes from [Unreleased] or empty version")

    lines = changelog_text.splitlines()
    collecting = False
    collected: list[str] = []

    for line in lines:
        match = SECTION_HEADING.match(line)
        if match:
            sec_name = match.group(1).strip()
            sec_date = match.group(2)
            if collecting:
                break
            if sec_name.lower() == "unreleased":
                continue
            if sec_name == version:
                if not sec_date:
                    raise ValueError(f"Section ## [{version}] is missing a release date")
                collecting = True
            continue
        if collecting:
            collected.append(line)

    if not collecting:
        raise ValueError(f"CHANGELOG.md has no dated section for version {version}")

    body = "\n".join(collected).strip()
    if not body:
        raise ValueError(f"CHANGELOG.md section for version {version} is empty")

    if len(body) <= max_chars:
        return body

    tag = f"v{version}"
    suffix = f"\n\n… Full release notes: https://github.com/{repo}/releases/tag/{tag}"
    budget = max(0, max_chars - len(suffix))
    clipped = body[:budget].rstrip()
    # Prefer breaking cleanly at a newline or space if available.
    if "\n" in clipped and len(clipped) > 40:
        clipped = clipped.rsplit("\n", 1)[0].rstrip()
    elif " " in clipped and len(clipped) > 40:
        clipped = clipped.rsplit(" ", 1)[0].rstrip()
    return clipped + suffix


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--changelog", type=Path, default=Path("CHANGELOG.md"))
    parser.add_argument("--tag", required=True, help="Release tag or version, e.g. v0.1.4")
    parser.add_argument("--repo", default=DEFAULT_REPO, help="GitHub owner/repo")
    parser.add_argument("--max-chars", type=int, default=MAX_NOTES_CHARS)
    args = parser.parse_args(argv)

    try:
        text = args.changelog.read_text(encoding="utf-8")
        notes = extract_release_notes(
            text,
            args.tag,
            repo=args.repo,
            max_chars=args.max_chars,
        )
    except (OSError, ValueError) as exc:
        print(f"extract_release_notes: {exc}", file=sys.stderr)
        return 1

    sys.stdout.write(notes)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
