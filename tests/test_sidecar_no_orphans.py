# SPDX-License-Identifier: Apache-2.0
"""Tests for G10: sidecar exits within 5 s when parent stdin pipe closes."""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_SCENE = REPO_ROOT / "tests" / "fixtures" / "synthetic_scene"


def test_serve_exits_within_5s_when_parent_stdin_closes(tmp_path: Path) -> None:
    token_file = tmp_path / "token.txt"
    token_file.write_text("g10-synthetic-token-value\n", encoding="utf-8")
    token_file.chmod(0o600)
    port_file = tmp_path / "port.txt"

    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "coperceive",
            "serve",
            "--host",
            "127.0.0.1",
            "--port",
            "0",
            "--port-file",
            str(port_file),
            "--token-file",
            str(token_file),
            "--root",
            str(FIXTURE_SCENE),
            "--exit-on-stdin-eof",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        # Wait until the server has bound its port and written port_file.
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            if port_file.is_file() and port_file.read_text(encoding="utf-8").strip():
                break
            assert proc.poll() is None, (
                f"serve exited early: {proc.stderr.read() if proc.stderr else b''}"
            )
            time.sleep(0.05)
        assert port_file.is_file(), "serve did not write port_file in time"

        # Simulate parent death: close stdin pipe write end.
        assert proc.stdin is not None
        proc.stdin.close()

        t0 = time.monotonic()
        proc.wait(timeout=5.0)
        elapsed = time.monotonic() - t0
        assert elapsed <= 5.0, f"sidecar took {elapsed:.2f}s to exit after stdin EOF"
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5.0)
