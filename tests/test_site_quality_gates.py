# SPDX-License-Identifier: Apache-2.0
"""Tests for G16: site bundle-size gate, tour.html axe gate, and port-race removal."""

from __future__ import annotations

import gzip
import os
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SITE_DIST = REPO_ROOT / "site" / "dist"
RUN_LIGHTHOUSE = REPO_ROOT / "scripts" / "site" / "run_lighthouse.py"
MEASURE_SCRIPT = REPO_ROOT / "scripts" / "site" / "measure_and_record.py"
CI_YML = REPO_ROOT / ".github" / "workflows" / "ci.yml"

# Measured on release/v0.1.4 (ce70d357, srun job 911714, 2026-12-22):
# js_gz = 97,980 B, css_gz = 6,546 B, total_gz = 104,526 B; +5% = 109,752 B.
BASE_BUNDLE_GZIP_BYTES = 104_526
MAX_BUNDLE_GZIP_BYTES = int(BASE_BUNDLE_GZIP_BYTES * 1.05)


def test_site_scripts_bind_port_zero_directly_without_pick_then_bind_race() -> None:
    """Fails on the old find_free_port() pick-then-bind pattern (G16 / L1)."""
    for script in (RUN_LIGHTHOUSE, MEASURE_SCRIPT):
        text = script.read_text(encoding="utf-8")
        assert "def find_free_port" not in text, (
            f"{script.name} still uses pick-then-bind find_free_port()"
        )
        assert 'HTTPServer(("127.0.0.1", 0)' in text, (
            f"{script.name} must bind port 0 directly via HTTPServer(('127.0.0.1', 0), ...)"
        )


def test_site_bundle_size_within_five_percent_of_base() -> None:
    if not (SITE_DIST / "index.html").is_file():
        if os.environ.get("COPERCEIVE_E2E_REQUIRED") == "1":
            pytest.fail(f"site/dist not built at {SITE_DIST}")
        pytest.skip(f"site/dist not built at {SITE_DIST}")

    js_gz = sum(
        len(gzip.compress(p.read_bytes(), compresslevel=6, mtime=0))
        for p in sorted(SITE_DIST.rglob("*.js"))
    )
    css_gz = sum(
        len(gzip.compress(p.read_bytes(), compresslevel=6, mtime=0))
        for p in sorted(SITE_DIST.rglob("*.css"))
    )
    total_gz = js_gz + css_gz
    assert total_gz <= MAX_BUNDLE_GZIP_BYTES, (
        f"Site JS+CSS gzipped bundle grew beyond +5% budget: "
        f"current={total_gz} B (js={js_gz}, css={css_gz}), "
        f"base={BASE_BUNDLE_GZIP_BYTES} B, max={MAX_BUNDLE_GZIP_BYTES} B"
    )


def test_ci_landing_job_enforces_lighthouse_and_a11y_gates() -> None:
    ci_text = CI_YML.read_text(encoding="utf-8")
    start = ci_text.index("\n  landing:")
    end = ci_text.index("\n  docs:", start)
    landing = ci_text[start:end]
    assert "run_lighthouse.py --enforce-gates" in landing
    assert 'COPERCEIVE_E2E_REQUIRED: "1"' in landing
    assert "tests/test_landing_page.py" in landing
