# SPDX-License-Identifier: Apache-2.0
"""Tests for F3: CI evidence allow-list staging, secret scanner, and workflow wiring."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, cast

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
ALLOWLIST_PATH = REPO_ROOT / "scripts" / "ci" / "evidence_allowlist.json"
STAGE_SCRIPT = REPO_ROOT / "scripts" / "ci" / "stage_evidence.py"
SCAN_SCRIPT = REPO_ROOT / "scripts" / "ci" / "scan_evidence.py"
CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"
BENCH_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "viewer-bench.yml"


def _load_module(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _run_scanner(evidence_dir: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCAN_SCRIPT), str(evidence_dir)],
        capture_output=True,
        text=True,
        check=False,
    )


def test_clean_evidence_folder_and_sha256_digests_pass(tmp_path: Path) -> None:
    ev = tmp_path / "evidence"
    ev.mkdir()
    (ev / "01-connect.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
    # Ordinary SHA-256 hex digest in a log must NOT false-positive (PM Condition 2).
    (ev / "smoke.log").write_text(
        "sha256=e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855\n"
        "Authorization: Bearer <redacted>\n"
        "token=<redacted>\n",
        encoding="utf-8",
    )
    res = _run_scanner(ev)
    assert res.returncode == 0, res.stderr


def test_planted_token_file_and_secret_content_caught_without_leaking_value(
    tmp_path: Path,
) -> None:
    secret_val = "a1b2c3d4e5f60718293a4b5c6d7e8f90"
    ev = tmp_path / "evidence"
    ev.mkdir()
    (ev / "token-1234.txt").write_text(secret_val + "\n", encoding="utf-8")
    res = _run_scanner(ev)
    assert res.returncode != 0
    assert "denied-filename" in res.stderr
    assert secret_val not in res.stdout
    assert secret_val not in res.stderr


def test_planted_secret_in_filename_never_leaks_to_stdout_or_stderr(tmp_path: Path) -> None:
    # PM Condition 5: secret value embedded in filename must never appear in stdout/stderr.
    secret_tok = "ghp_" + "9X8y7Z6w5V4u3T2s1R0q9P8o7N6m5L4k3J2i"
    ev = tmp_path / "evidence"
    ev.mkdir()
    (ev / f"leak-{secret_tok}.log").write_text("benign line\n", encoding="utf-8")
    res = _run_scanner(ev)
    assert res.returncode != 0
    assert "secret-in-filename" in res.stderr
    assert secret_tok not in res.stdout
    assert secret_tok not in res.stderr


def test_planted_openssh_private_key_and_bearer_caught_without_leaking(tmp_path: Path) -> None:
    key_body = "b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQ"
    ev = tmp_path / "evidence"
    ev.mkdir()
    (ev / "debug.log").write_text(
        f"-----BEGIN OPENSSH PRIVATE KEY-----\n{key_body}\n-----END OPENSSH PRIVATE KEY-----\n",
        encoding="utf-8",
    )
    res = _run_scanner(ev)
    assert res.returncode != 0
    assert "private-key-header" in res.stderr
    assert key_body not in res.stdout
    assert key_body not in res.stderr

    # Also check bearer header and context-matched app token in logs.
    ev2 = tmp_path / "evidence2"
    ev2.mkdir()
    bearer_secret = "SuperSecretBearerToken99887766"
    (ev2 / "http.log").write_text(f"Authorization: Bearer {bearer_secret}\n", encoding="utf-8")
    res2 = _run_scanner(ev2)
    assert res2.returncode != 0
    assert "bearer-auth-header" in res2.stderr
    assert bearer_secret not in res2.stdout
    assert bearer_secret not in res2.stderr


def test_planted_large_file_caught(tmp_path: Path) -> None:
    ev = tmp_path / "evidence"
    ev.mkdir()
    big = ev / "huge.log"
    with big.open("wb") as fh:
        fh.seek(52_428_801)
        fh.write(b"\0")
    res = _run_scanner(ev)
    assert res.returncode != 0
    assert "file-too-large" in res.stderr


def test_stage_and_scan_refuse_planted_symlinks(tmp_path: Path) -> None:
    # PM Condition 3: both stage_evidence.py and scan_evidence.py must refuse symlinks.
    outside = tmp_path / "outside.log"
    outside.write_text("outside data\n", encoding="utf-8")

    src = tmp_path / "src"
    src.mkdir()
    (src / "escape.log").symlink_to(outside)

    stage_mod = _load_module("stage_evidence_mod", STAGE_SCRIPT)
    out = tmp_path / "evidence"
    with pytest.raises(ValueError, match="symlink"):
        stage_mod.stage_evidence([src], out)

    out.mkdir(exist_ok=True)
    (out / "planted-link.log").symlink_to(outside)
    res = _run_scanner(out)
    assert res.returncode != 0
    assert "symlink-not-allowed" in res.stderr


def test_workflow_evidence_uploads_are_staged_and_scanned() -> None:
    """T2: Every evidence upload in ci.yml and viewer-bench.yml uploads only evidence/
    and is preceded by scan_evidence.py with matching if: always() gating."""
    allowlist = json.loads(ALLOWLIST_PATH.read_text(encoding="utf-8"))
    build_artifact_names = set(allowlist["build_artifact_upload_allowlist"])

    for wf_path in (CI_WORKFLOW, BENCH_WORKFLOW):
        wf = yaml.safe_load(wf_path.read_text(encoding="utf-8"))
        jobs = cast(dict[str, Any], wf["jobs"])
        for job_name, job in jobs.items():
            steps = cast(list[dict[str, Any]], job.get("steps", []))
            for idx, step in enumerate(steps):
                uses = str(step.get("uses", ""))
                if not uses.startswith("actions/upload-artifact"):
                    continue
                with_cfg = cast(dict[str, Any], step.get("with", {}))
                art_name = str(with_cfg.get("name", ""))
                if art_name in build_artifact_names:
                    continue

                upload_path = str(with_cfg.get("path", "")).strip()
                assert "\n" not in upload_path, (
                    f"{wf_path.name}:{job_name}:{art_name} must upload a single evidence/ dir, "
                    f"got multiline path {upload_path!r}"
                )
                assert "/evidence/" in upload_path or upload_path.startswith("evidence/"), (
                    f"{wf_path.name}:{job_name}:{art_name} uploads outside evidence/: "
                    f"{upload_path!r}"
                )

                assert idx > 0, f"{wf_path.name}:{job_name}:{art_name} has no preceding scan step"
                prev = steps[idx - 1]
                prev_run = str(prev.get("run", ""))
                assert "scan_evidence.py" in prev_run, (
                    f"{wf_path.name}:{job_name}:{art_name} is not immediately preceded by "
                    f"scan_evidence.py"
                )
                prev_id = str(prev.get("id", ""))
                step_if = str(step.get("if", ""))
                prev_if = str(prev.get("if", ""))
                if "always()" in step_if:
                    assert "always()" in prev_if, (
                        f"{wf_path.name}:{job_name}:{art_name} scan step must have if: always()"
                    )
                    assert prev_id and f"steps.{prev_id}.outcome == 'success'" in step_if, (
                        f"{wf_path.name}:{job_name}:{art_name} upload must depend on "
                        f"steps.{prev_id}.outcome == 'success'"
                    )
