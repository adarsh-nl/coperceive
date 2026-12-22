#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Stage allow-listed CI evidence files into a dedicated evidence/ directory.

Refuses symlinks and any resolved path escaping the source root, and copies
only regular files whose extension is allow-listed, whose name is not denied,
and whose size is within the configured limit.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import shutil
import sys
from pathlib import Path
from typing import cast

DEFAULT_ALLOWLIST = Path(__file__).resolve().with_name("evidence_allowlist.json")


def load_allowlist(path: Path = DEFAULT_ALLOWLIST) -> dict[str, object]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Allow-list must be a JSON object: {path}")
    return cast(dict[str, object], data)


def _is_denied_name(name: str, denied_globs: list[str]) -> bool:
    lower = name.lower()
    return any(fnmatch.fnmatch(lower, pat.lower()) for pat in denied_globs)


def stage_evidence(
    sources: list[Path],
    out_dir: Path,
    *,
    allowlist_path: Path = DEFAULT_ALLOWLIST,
) -> list[Path]:
    """Copy allow-listed files from ``sources`` into ``out_dir``.

    Raises ``ValueError`` if any source path or discovered entry is a symlink
    or resolves outside its source root.
    """
    cfg = load_allowlist(allowlist_path)
    allowed_exts = {str(e).lower() for e in cast(list[object], cfg["allowed_extensions"])}
    denied_globs = [str(g) for g in cast(list[object], cfg["denied_filename_globs"])]
    max_bytes = int(cast(int, cfg["max_file_bytes"]))

    if out_dir.exists() and out_dir.is_symlink():
        raise ValueError(f"Refusing symlink destination: {out_dir}")
    out_dir.mkdir(parents=True, exist_ok=True)
    out_resolved = out_dir.resolve()

    staged: list[Path] = []
    for src in sources:
        if src.is_symlink():
            raise ValueError(f"Refusing symlink source: {src}")
        if not src.exists():
            continue
        if src.is_file():
            src_root = src.parent.resolve()
            candidates = [(src, Path(src.name))]
        elif src.is_dir():
            src_root = src.resolve()
            candidates: list[tuple[Path, Path]] = []
            for entry in sorted(src.rglob("*")):
                if entry.is_symlink():
                    raise ValueError(f"Refusing symlink inside source tree: {entry}")
                resolved = entry.resolve()
                if not resolved.is_relative_to(src_root):
                    raise ValueError(f"Refusing path outside source root: {entry}")
                if entry.is_file():
                    candidates.append((entry, entry.relative_to(src)))
        else:
            continue

        for entry, rel in candidates:
            resolved = entry.resolve()
            if not resolved.is_relative_to(src_root):
                raise ValueError(f"Refusing path outside source root: {entry}")
            if _is_denied_name(entry.name, denied_globs):
                continue
            if entry.suffix.lower() not in allowed_exts:
                continue
            if entry.stat().st_size > max_bytes:
                continue
            dest = out_dir / rel
            if dest.parent != out_dir:
                dest.parent.mkdir(parents=True, exist_ok=True)
            if not dest.resolve().is_relative_to(out_resolved):
                raise ValueError(f"Refusing destination outside evidence dir: {dest}")
            shutil.copy2(entry, dest)
            staged.append(dest)
    return staged


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--src",
        type=Path,
        action="append",
        required=True,
        help="Source file or directory to stage (repeatable)",
    )
    parser.add_argument(
        "--out",
        type=Path,
        required=True,
        help="Dedicated evidence/ output directory",
    )
    parser.add_argument(
        "--allowlist",
        type=Path,
        default=DEFAULT_ALLOWLIST,
        help="Path to evidence_allowlist.json",
    )
    args = parser.parse_args(argv)
    try:
        staged = stage_evidence(args.src, args.out, allowlist_path=args.allowlist)
    except ValueError as exc:
        print(f"stage_evidence: {exc}", file=sys.stderr)
        return 1
    print(f"stage_evidence: staged {len(staged)} file(s) into {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
