# SPDX-License-Identifier: Apache-2.0
"""Tests for G19: extracting CHANGELOG release notes and preserving latest.json structure."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
EXTRACT_SCRIPT = REPO_ROOT / "scripts" / "desktop" / "extract_release_notes.py"
WRITE_LATEST_SCRIPT = REPO_ROOT / "scripts" / "desktop" / "write_latest_json.py"


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


SAMPLE_CHANGELOG = """# Changelog

## [Unreleased]

### Added
- Unreleased work that must never ship in latest.json.

## [0.1.4] - 2026-12-22

### Added
- In-app release notes from CHANGELOG.

### Fixed
- Desktop CSP and cleanup.

## [0.1.3] - 2026-12-15

### Fixed
- Final section with nothing after it.
"""


def test_extract_normal_section() -> None:
    mod = _load("extract_release_notes_mod", EXTRACT_SCRIPT)
    notes = mod.extract_release_notes(SAMPLE_CHANGELOG, "v0.1.4")
    assert "In-app release notes from CHANGELOG." in notes
    assert "Desktop CSP and cleanup." in notes
    assert "Unreleased work" not in notes
    assert "Final section" not in notes


def test_extract_missing_section_fails() -> None:
    mod = _load("extract_release_notes_mod", EXTRACT_SCRIPT)
    with pytest.raises(ValueError, match="no dated section"):
        mod.extract_release_notes(SAMPLE_CHANGELOG, "v9.9.9")


def test_extract_refuses_unreleased() -> None:
    mod = _load("extract_release_notes_mod", EXTRACT_SCRIPT)
    with pytest.raises(ValueError, match="Unreleased"):
        mod.extract_release_notes(SAMPLE_CHANGELOG, "Unreleased")


def test_extract_final_section_with_nothing_after_it() -> None:
    mod = _load("extract_release_notes_mod", EXTRACT_SCRIPT)
    notes = mod.extract_release_notes(SAMPLE_CHANGELOG, "0.1.3")
    assert "Final section with nothing after it." in notes


def test_extract_enforces_length_cap_with_full_notes_link() -> None:
    mod = _load("extract_release_notes_mod", EXTRACT_SCRIPT)
    long_lines = "\n".join(f"- Item {i}: " + ("x" * 60) for i in range(40))
    cl = f"# Changelog\n\n## [0.1.4] - 2026-12-22\n\n{long_lines}\n"
    notes = mod.extract_release_notes(cl, "v0.1.4", max_chars=400)
    assert len(notes) <= 400
    assert "https://github.com/adarsh-nl/coperceive/releases/tag/v0.1.4" in notes


def test_extract_real_changelog_0_1_3() -> None:
    mod = _load("extract_release_notes_mod", EXTRACT_SCRIPT)
    real_cl = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    notes = mod.extract_release_notes(real_cl, "v0.1.3")
    assert len(notes) <= mod.MAX_NOTES_CHARS
    assert "Settings" in notes


def test_latest_json_structure_unchanged_except_notes(tmp_path: Path) -> None:
    """R3: Passing --notes changes only the `notes` field in latest.json."""
    mod = _load("write_latest_json_mod", WRITE_LATEST_SCRIPT)
    conf = tmp_path / "tauri.conf.json"
    conf.write_text(json.dumps({"version": "0.1.4"}), encoding="utf-8")
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "Coperceive_aarch64.app.tar.gz").write_bytes(b"tar")
    (assets / "Coperceive_aarch64.app.tar.gz.sig").write_text("sig-mac\n", encoding="utf-8")
    (assets / "Coperceive_0.1.4_x64-setup.exe").write_bytes(b"exe")
    (assets / "Coperceive_0.1.4_x64-setup.exe.sig").write_text("sig-win\n", encoding="utf-8")
    (assets / "Coperceive_0.1.4_amd64.AppImage").write_bytes(b"img")
    (assets / "Coperceive_0.1.4_amd64.AppImage.sig").write_text("sig-lin\n", encoding="utf-8")

    out_default = tmp_path / "latest-default.json"
    out_notes = tmp_path / "latest-notes.json"

    assert (
        mod.main(
            [
                "--conf",
                str(conf),
                "--tag",
                "v0.1.4",
                "--assets",
                str(assets),
                "--repo",
                "adarsh-nl/coperceive",
                "--out",
                str(out_default),
                "--require-all",
            ]
        )
        == 0
    )
    assert (
        mod.main(
            [
                "--conf",
                str(conf),
                "--tag",
                "v0.1.4",
                "--assets",
                str(assets),
                "--repo",
                "adarsh-nl/coperceive",
                "--out",
                str(out_notes),
                "--notes",
                "### Fixed\n- Release notes test.",
                "--require-all",
            ]
        )
        == 0
    )

    m_default = json.loads(out_default.read_text(encoding="utf-8"))
    m_notes = json.loads(out_notes.read_text(encoding="utf-8"))
    assert m_notes["notes"] == "### Fixed\n- Release notes test."
    assert set(m_default.keys()) == set(m_notes.keys())
    for key in m_default:
        if key not in ("notes", "pub_date"):
            assert m_default[key] == m_notes[key], f"mismatch on key {key}"


def test_release_workflow_tag_gate_and_non_tag_fallback() -> None:
    """release.yml checks CHANGELOG early on tag runs and falls back on non-tag runs."""
    wf = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    checks_idx = wf.index("  checks:\n")
    build_idx = wf.index("  build-macos:\n")
    publish_idx = wf.index("  publish-release:\n")

    checks_block = wf[checks_idx:build_idx]
    assert "if: github.ref_type == 'tag'" in checks_block
    assert "scripts/desktop/extract_release_notes.py" in checks_block

    publish_block = wf[publish_idx:]
    assert 'if [ "${GITHUB_REF_TYPE:-}" != "tag" ]; then' in publish_block
    assert "omitting --notes" in publish_block
    assert "scripts/desktop/extract_release_notes.py" in publish_block
    assert '"${NOTES_ARGS[@]}"' in publish_block
