#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Scan a staged CI evidence/ folder before upload.

Fails non-zero if any file is a symlink, escapes the evidence root, exceeds
the size cap (50 MiB), has a denied/secret-bearing filename, or contains
private keys, GitHub tokens, bearer headers, or context-matched app tokens.

Never prints matched secret values (and redacts filenames that themselves
contain secret patterns).
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import re
import sys
from pathlib import Path
from typing import cast

DEFAULT_ALLOWLIST = Path(__file__).resolve().with_name("evidence_allowlist.json")

# Content patterns: context-aware so ordinary SHA-256 hex digests do not false-positive.
CONTENT_RULES: list[tuple[str, re.Pattern[str]]] = [
    (
        "private-key-header",
        re.compile(r"-----BEGIN [A-Z0-9 ]*(?:PRIVATE KEY|KEY)-----"),
    ),
    (
        "github-token-prefix",
        re.compile(
            r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{16,}\b|\bgithub_pat_[A-Za-z0-9_]{16,}\b"
        ),
    ),
    (
        "bearer-auth-header",
        re.compile(
            r"authorization\s*:\s*bearer\s+(?!<redacted\b)(?!REDACTED\b)[A-Za-z0-9._~+/=-]{8,}",
            re.IGNORECASE,
        ),
    ),
    (
        "app-token-value",
        re.compile(
            r"(?:(?:viewer[_-]?)?token|ctrl_secret|auth_secret)\s*[:=]\s*"
            r"['\"]?(?!<redacted\b)(?!REDACTED\b)[0-9a-fA-F]{16,}['\"]?",
            re.IGNORECASE,
        ),
    ),
]

# Secret prefixes that must never appear in a filename either.
FILENAME_SECRET_PATTERN = re.compile(
    r"(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]+|github_pat_[A-Za-z0-9_]+|bearer[-_\s]+[A-Za-z0-9._~+/=-]{8,}",
    re.IGNORECASE,
)

BINARY_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".mp4", ".webm", ".gif"}


def _load_allowlist(path: Path) -> dict[str, object]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Allow-list must be a JSON object: {path}")
    return cast(dict[str, object], data)


def _safe_display_path(rel: Path, *, redact_name: bool = False) -> str:
    if redact_name or FILENAME_SECRET_PATTERN.search(rel.as_posix()):
        parent = rel.parent.as_posix()
        return "<redacted-filename>" if parent in ("", ".") else f"{parent}/<redacted-filename>"
    return rel.as_posix()


def scan_evidence_dir(
    evidence_dir: Path,
    *,
    allowlist_path: Path = DEFAULT_ALLOWLIST,
) -> list[tuple[str, str]]:
    """Return list of ``(safe_path, rule_name)`` findings for ``evidence_dir``."""
    cfg = _load_allowlist(allowlist_path)
    denied_globs = [str(g) for g in cast(list[object], cfg["denied_filename_globs"])]
    max_bytes = int(cast(int, cfg["max_file_bytes"]))

    if evidence_dir.is_symlink():
        return [("<evidence-root>", "symlink-not-allowed")]
    if not evidence_dir.exists():
        return []
    if not evidence_dir.is_dir():
        return [(evidence_dir.name, "not-a-directory")]

    root_resolved = evidence_dir.resolve()
    findings: list[tuple[str, str]] = []

    for entry in sorted(evidence_dir.rglob("*")):
        rel = entry.relative_to(evidence_dir)
        if entry.is_symlink():
            findings.append((_safe_display_path(rel), "symlink-not-allowed"))
            continue
        resolved = entry.resolve()
        if not resolved.is_relative_to(root_resolved):
            findings.append((_safe_display_path(rel), "path-outside-evidence-root"))
            continue
        if not entry.is_file():
            continue

        lower_name = entry.name.lower()
        if FILENAME_SECRET_PATTERN.search(entry.name):
            findings.append((_safe_display_path(rel, redact_name=True), "secret-in-filename"))
            continue
        if any(fnmatch.fnmatch(lower_name, pat.lower()) for pat in denied_globs):
            findings.append((_safe_display_path(rel, redact_name=True), "denied-filename"))
            continue

        size = entry.stat().st_size
        if size > max_bytes:
            findings.append((_safe_display_path(rel), "file-too-large"))
            continue

        if entry.suffix.lower() in BINARY_EXTENSIONS:
            continue

        try:
            text = entry.read_text(encoding="utf-8", errors="replace")
        except OSError:
            findings.append((_safe_display_path(rel), "unreadable-file"))
            continue

        for rule_name, pattern in CONTENT_RULES:
            if pattern.search(text):
                findings.append((_safe_display_path(rel), rule_name))
                break

    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence_dir", type=Path, help="Staged evidence/ directory to scan")
    parser.add_argument(
        "--allowlist",
        type=Path,
        default=DEFAULT_ALLOWLIST,
        help="Path to evidence_allowlist.json",
    )
    args = parser.parse_args(argv)
    findings = scan_evidence_dir(args.evidence_dir, allowlist_path=args.allowlist)
    if findings:
        for safe_path, rule in findings:
            print(f"EVIDENCE_SCAN_FAIL path={safe_path} rule={rule}", file=sys.stderr)
        return 1
    print(f"EVIDENCE_SCAN_OK dir={args.evidence_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
