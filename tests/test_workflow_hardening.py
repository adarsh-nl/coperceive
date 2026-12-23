# SPDX-License-Identifier: Apache-2.0
"""Tests for G6: GitHub Actions workflow hardening across all 4 workflows."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, cast

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_DIR = REPO_ROOT / ".github" / "workflows"
WORKFLOWS = ("ci.yml", "pages.yml", "viewer-bench.yml", "release.yml")

SHA_PIN_RE = re.compile(r"^[^@\s]+@[0-9a-f]{40}$")
UNTRUSTED_RUN_RE = re.compile(
    r"\$\{\{\s*(?:github\.event\.|github\.head_ref|github\.base_ref|inputs\.)",
)


def _load(name: str) -> dict[Any, Any]:
    return cast(dict[Any, Any], yaml.safe_load((WORKFLOW_DIR / name).read_text(encoding="utf-8")))


def test_all_third_party_actions_are_pinned_to_full_commit_sha() -> None:
    for wf_name in WORKFLOWS:
        wf = _load(wf_name)
        raw = (WORKFLOW_DIR / wf_name).read_text(encoding="utf-8")
        jobs = cast(dict[str, Any], wf["jobs"])
        for job_name, job in jobs.items():
            for step in cast(list[dict[str, Any]], job.get("steps", [])):
                uses = step.get("uses")
                if not isinstance(uses, str) or uses.startswith("./"):
                    continue
                assert SHA_PIN_RE.match(uses), (
                    f"{wf_name}:{job_name}: action {uses!r} is not pinned to a 40-char commit SHA"
                )
        # Every pinned uses: line must also carry a version/ref comment (e.g. `# v4`).
        for line_no, line in enumerate(raw.splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("uses:") or stripped.startswith("- uses:"):
                assert "#" in stripped, (
                    f"{wf_name}:{line_no}: pinned action missing '# <ref>' comment: {stripped}"
                )


def test_top_level_permissions_are_contents_read_and_no_pull_request_target() -> None:
    for wf_name in WORKFLOWS:
        wf = _load(wf_name)
        assert wf.get("permissions") == {"contents": "read"}, (
            f"{wf_name}: top-level permissions must be contents: read, got {wf.get('permissions')}"
        )
        # PyYAML parses bare `on:` as boolean True.
        triggers = wf.get("on", wf.get(True, {}))
        if isinstance(triggers, dict):
            assert "pull_request_target" not in triggers, (
                f"{wf_name}: pull_request_target is forbidden"
            )
        elif isinstance(triggers, list):
            assert "pull_request_target" not in triggers, (
                f"{wf_name}: pull_request_target is forbidden"
            )


def test_every_checkout_sets_persist_credentials_false() -> None:
    for wf_name in WORKFLOWS:
        wf = _load(wf_name)
        jobs = cast(dict[str, Any], wf["jobs"])
        for job_name, job in jobs.items():
            for step in cast(list[dict[str, Any]], job.get("steps", [])):
                uses = str(step.get("uses", ""))
                if not uses.startswith("actions/checkout@"):
                    continue
                with_cfg = cast(dict[str, Any], step.get("with", {}))
                assert with_cfg.get("persist-credentials") is False, (
                    f"{wf_name}:{job_name}: actions/checkout must set persist-credentials: false"
                )


def test_no_untrusted_context_interpolated_directly_into_run() -> None:
    for wf_name in WORKFLOWS:
        wf = _load(wf_name)
        jobs = cast(dict[str, Any], wf["jobs"])
        for job_name, job in jobs.items():
            for step in cast(list[dict[str, Any]], job.get("steps", [])):
                run = step.get("run")
                if not isinstance(run, str):
                    continue
                match = UNTRUSTED_RUN_RE.search(run)
                assert match is None, (
                    f"{wf_name}:{job_name}: untrusted expression {match.group(0)!r} "
                    "interpolated directly into run: (pass via env: instead)"
                )


def test_concurrency_on_pr_workflows_and_absent_on_release() -> None:
    for wf_name in ("ci.yml", "pages.yml"):
        wf = _load(wf_name)
        conc = wf.get("concurrency")
        assert isinstance(conc, dict) and "group" in conc and "cancel-in-progress" in conc, (
            f"{wf_name}: expected concurrency group with cancel-in-progress"
        )
    rel = _load("release.yml")
    assert "concurrency" not in rel, "release.yml must not set concurrency for tag runs"
