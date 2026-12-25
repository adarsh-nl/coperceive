# SPDX-License-Identifier: Apache-2.0
"""Ensure all release-versioned manifests, lockfiles, and scripts agree."""

from __future__ import annotations

import json
import re
import shutil
import tomllib
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]


def collect_versions(root: Path) -> dict[str, str]:
    """Read the version string from every release-versioned file under ``root``."""
    versions: dict[str, str] = {}

    pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    versions["pyproject.toml"] = str(pyproject["project"]["version"])

    uv_lock = tomllib.loads((root / "uv.lock").read_text(encoding="utf-8"))
    uv_pkg = next(
        (pkg for pkg in uv_lock.get("package", []) if pkg.get("name") == "coperceive"),
        None,
    )
    assert uv_pkg is not None, "coperceive entry missing from uv.lock"
    versions["uv.lock:coperceive"] = str(uv_pkg["version"])

    cargo_toml = tomllib.loads((root / "src-tauri" / "Cargo.toml").read_text(encoding="utf-8"))
    versions["src-tauri/Cargo.toml"] = str(cargo_toml["package"]["version"])

    cargo_lock = tomllib.loads((root / "src-tauri" / "Cargo.lock").read_text(encoding="utf-8"))
    cargo_pkg = next(
        (pkg for pkg in cargo_lock.get("package", []) if pkg.get("name") == "coperceive-desktop"),
        None,
    )
    assert cargo_pkg is not None, "coperceive-desktop entry missing from src-tauri/Cargo.lock"
    versions["src-tauri/Cargo.lock:coperceive-desktop"] = str(cargo_pkg["version"])

    tauri_conf = json.loads((root / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))
    versions["src-tauri/tauri.conf.json"] = str(tauri_conf["version"])

    site_pkg = json.loads((root / "site" / "package.json").read_text(encoding="utf-8"))
    versions["site/package.json"] = str(site_pkg["version"])

    site_lock = json.loads((root / "site" / "package-lock.json").read_text(encoding="utf-8"))
    versions["site/package-lock.json"] = str(site_lock["version"])
    versions["site/package-lock.json:packages['']"] = str(site_lock["packages"][""]["version"])

    # The desktop web package: not shown to users (the app reports the Tauri bundle
    # version), but kept at the release version like the others, set by hand.
    web_pkg = json.loads((root / "web" / "package.json").read_text(encoding="utf-8"))
    versions["web/package.json"] = str(web_pkg["version"])

    web_lock = json.loads((root / "web" / "package-lock.json").read_text(encoding="utf-8"))
    versions["web/package-lock.json"] = str(web_lock["version"])
    versions["web/package-lock.json:packages['']"] = str(web_lock["packages"][""]["version"])

    sync_sh = (root / "scripts" / "desktop" / "sync_version.sh").read_text(encoding="utf-8")
    m_echo = re.search(r'\|\|\s*echo\s+"([^"]+)"', sync_sh)
    m_fallback = re.search(r'if \[ -z "\$\{VERSION\}" \].*?\n\s*VERSION="([^"]+)"', sync_sh)
    assert m_echo is not None, "fallback echo missing in scripts/desktop/sync_version.sh"
    assert m_fallback is not None, "default VERSION missing in scripts/desktop/sync_version.sh"
    versions["scripts/desktop/sync_version.sh:echo"] = m_echo.group(1)
    versions["scripts/desktop/sync_version.sh:default"] = m_fallback.group(1)

    return versions


def assert_versions_agree(root: Path) -> dict[str, str]:
    """Assert that every collected version source matches ``pyproject.toml``."""
    versions = collect_versions(root)
    expected = versions["pyproject.toml"]
    mismatches = {k: v for k, v in versions.items() if v != expected}
    assert not mismatches, (
        f"Version sources disagree (expected {expected!r} from pyproject.toml): {mismatches}"
    )
    return versions


def test_all_version_sources_agree() -> None:
    versions = assert_versions_agree(ROOT)
    assert versions["pyproject.toml"] == "0.1.4"


def test_version_mismatch_is_detected(tmp_path: Path) -> None:
    """Mutating any single version source must cause assert_versions_agree to fail."""
    files = (
        "pyproject.toml",
        "uv.lock",
        "src-tauri/Cargo.toml",
        "src-tauri/Cargo.lock",
        "src-tauri/tauri.conf.json",
        "site/package.json",
        "site/package-lock.json",
        "web/package.json",
        "web/package-lock.json",
        "scripts/desktop/sync_version.sh",
    )
    for rel in files:
        dest = tmp_path / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / rel, dest)

    assert_versions_agree(tmp_path)

    for rel in files:
        backup = (tmp_path / rel).read_text(encoding="utf-8")
        try:
            mutated = backup.replace("0.1.4", "0.1.3", 1)
            assert mutated != backup, f"expected 0.1.4 in {rel}"
            (tmp_path / rel).write_text(mutated, encoding="utf-8")
            with pytest.raises(AssertionError, match="Version sources disagree"):
                assert_versions_agree(tmp_path)
        finally:
            (tmp_path / rel).write_text(backup, encoding="utf-8")


WEB_VERSION_FIELDS = (
    ("web/package.json", ("version",)),
    ("web/package-lock.json", ("version",)),
    ("web/package-lock.json", ("packages", "", "version")),
)


@pytest.mark.parametrize(("rel", "keys"), WEB_VERSION_FIELDS)
def test_each_web_version_field_is_checked(tmp_path: Path, rel: str, keys: tuple[str, ...]) -> None:
    """Each of the three web version fields, changed on its own, is a mismatch."""
    for name in (
        "pyproject.toml",
        "uv.lock",
        "src-tauri/Cargo.toml",
        "src-tauri/Cargo.lock",
        "src-tauri/tauri.conf.json",
        "site/package.json",
        "site/package-lock.json",
        "web/package.json",
        "web/package-lock.json",
        "scripts/desktop/sync_version.sh",
    ):
        dest = tmp_path / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / name, dest)
    assert_versions_agree(tmp_path)

    path = tmp_path / rel
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    holder = data
    for key in keys[:-1]:
        holder = holder[key]
    assert holder[keys[-1]] == "0.1.4"
    holder[keys[-1]] = "0.0.0"
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    with pytest.raises(AssertionError, match="Version sources disagree"):
        assert_versions_agree(tmp_path)


def test_sync_version_script_does_not_write_the_web_package() -> None:
    """The web version is set by hand: the release workflow's script leaves it alone."""
    sync_sh = (ROOT / "scripts" / "desktop" / "sync_version.sh").read_text(encoding="utf-8")
    assert "package.json" not in sync_sh
    assert "package-lock.json" not in sync_sh
