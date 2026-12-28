# SPDX-License-Identifier: Apache-2.0
"""Tests for the EXIT-trap temp-folder cleanup in scripts/desktop/smoke_test.sh (L5)."""

from __future__ import annotations

import os
import re
import stat
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SMOKE_SCRIPT = ROOT / "scripts" / "desktop" / "smoke_test.sh"


def _extract_cleanup_functions() -> str:
    """Extract cleanup_serve, preserve_safe_tmp_logs, and cleanup_all from smoke_test.sh."""
    text = SMOKE_SCRIPT.read_text(encoding="utf-8")
    start = text.index("cleanup_serve() {")
    end = text.index('SMOKE_TMPDIR="$(mktemp -d', start)
    return text[start:end]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash script test")
def test_cleanup_trap_removes_dir_on_failure_and_preserves_exit_status(tmp_path: Path) -> None:
    funcs = _extract_cleanup_functions()
    target = tmp_path / "coperceive-desktop-smoke-fail"
    target.mkdir()
    (target / "token.txt").write_text("secret-token\n", encoding="utf-8")
    sibling = tmp_path / "unrelated-folder"
    sibling.mkdir()
    (sibling / "keep.txt").write_text("keep\n", encoding="utf-8")

    harness = (
        "set -euo pipefail\n"
        f"{funcs}\n"
        f'SMOKE_TMPDIR="{target}"\n'
        'TMPDIR="${SMOKE_TMPDIR}"\n'
        "SMOKE_PASSED=0\n"
        "trap cleanup_all EXIT\n"
        "exit 17\n"
    )
    proc = subprocess.run(["bash", "-c", harness], capture_output=True, text=True)
    assert proc.returncode == 17, f"expected exit 17, got {proc.returncode}: {proc.stderr}"
    assert not target.exists(), "failing run must remove its recorded temp folder"
    assert (sibling / "keep.txt").is_file(), "unrelated sibling folder must remain untouched"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash script test")
def test_cleanup_trap_removes_dir_on_success_and_preserves_exit_zero(tmp_path: Path) -> None:
    funcs = _extract_cleanup_functions()
    target = tmp_path / "coperceive-desktop-smoke-pass"
    target.mkdir()
    (target / "token.txt").write_text("secret-token\n", encoding="utf-8")

    harness = (
        "set -euo pipefail\n"
        f"{funcs}\n"
        f'SMOKE_TMPDIR="{target}"\n'
        'TMPDIR="${SMOKE_TMPDIR}"\n'
        "SMOKE_PASSED=1\n"
        "trap cleanup_all EXIT\n"
        "exit 0\n"
    )
    proc = subprocess.run(["bash", "-c", harness], capture_output=True, text=True)
    assert proc.returncode == 0, f"expected exit 0, got {proc.returncode}: {proc.stderr}"
    assert not target.exists(), "passing run must remove its recorded temp folder"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash script test")
def test_cleanup_trap_with_empty_var_removes_nothing(tmp_path: Path) -> None:
    funcs = _extract_cleanup_functions()
    sentinel = tmp_path / "sentinel"
    sentinel.mkdir()
    (sentinel / "file.txt").write_text("safe\n", encoding="utf-8")

    harness = (
        "set -euo pipefail\n"
        f'cd "{tmp_path}"\n'
        f"{funcs}\n"
        'SMOKE_TMPDIR=""\n'
        "SMOKE_PASSED=0\n"
        "trap cleanup_all EXIT\n"
        "exit 23\n"
    )
    proc = subprocess.run(["bash", "-c", harness], capture_output=True, text=True)
    assert proc.returncode == 23, f"expected exit 23, got {proc.returncode}: {proc.stderr}"
    assert (sentinel / "file.txt").is_file(), "empty SMOKE_TMPDIR must not remove anything"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash script test")
def test_smoke_test_sh_failing_run_leaves_no_temp_folder(tmp_path: Path) -> None:
    """Run smoke_test.sh end-to-end against a stub .app whose sidecar exits immediately."""
    app_bundle = tmp_path / "Coperceive.app"
    py_dir = app_bundle / "Contents" / "Resources" / "python" / "bin"
    py_dir.mkdir(parents=True)
    fake_py = py_dir / "python3"
    fake_py.write_text(
        "#!/bin/bash\n"
        'if [ "${1:-}" = "--version" ]; then echo "Python 3.12.0"; exit 0; fi\n'
        'if [ "${1:-}" = "-c" ]; then echo "coperceive import verified from: stub"; exit 0; fi\n'
        # The server's turn: the script has made its temp folder and exports it as TMPDIR.
        '[ -d "${TMPDIR:-}" ] && printf "%s\\n" "${TMPDIR}" > "${SMOKE_FOLDER_FILE}"\n'
        "exit 42\n",
        encoding="utf-8",
    )
    fake_py.chmod(fake_py.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    # Only the folder this run makes: other tests run the same script at the same time.
    folder_file = tmp_path / "smoke-folder"
    env = os.environ.copy()
    env["SMOKE_FOLDER_FILE"] = str(folder_file)
    env.pop("GITHUB_STEP_SUMMARY", None)
    env.pop("COPERCEIVE_PRESERVE_LOGS_DIR", None)
    proc = subprocess.run(
        ["bash", str(SMOKE_SCRIPT), str(app_bundle), str(tmp_path / "missing.dmg")],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )

    assert proc.returncode == 3, (
        f"expected smoke_test.sh exit 3 when sidecar dies, got {proc.returncode}\n"
        f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    )
    folder = Path(folder_file.read_text(encoding="utf-8").strip())
    assert folder.name.startswith("coperceive-desktop-smoke-")
    assert not folder.exists(), f"smoke_test.sh left its temp folder behind on failure: {folder}"


def test_smoke_test_sh_trap_has_no_pattern_rm() -> None:
    text = SMOKE_SCRIPT.read_text(encoding="utf-8")
    assert "trap cleanup_all EXIT" in text
    assert 'rm -rf "${SMOKE_TMPDIR}"' in text
    # Never delete temp folders by glob/pattern match.
    assert not re.search(r"rm\s+-rf\s+[^\n]*coperceive-desktop-smoke-\*", text)
