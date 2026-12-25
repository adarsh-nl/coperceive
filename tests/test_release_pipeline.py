# SPDX-License-Identifier: Apache-2.0
"""The release workflow, the bundle version and the updater endpoint agree.

docs/release/v0.1.0-checklist.md, check R2. A release tag (``v0.1.1``) must
produce a bundle whose version is that tag, a ``latest.json`` that names it, at
the URL the app polls. Nothing here builds, signs or tags.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RELEASE_YML = ROOT / ".github" / "workflows" / "release.yml"
TAURI_CONF = ROOT / "src-tauri" / "tauri.conf.json"
SYNC_VERSION = ROOT / "scripts" / "desktop" / "sync_version.sh"
REPO = "adarsh-nl/coperceive"

_spec = importlib.util.spec_from_file_location(
    "write_latest_json", ROOT / "scripts" / "desktop" / "write_latest_json.py"
)
assert _spec is not None and _spec.loader is not None
wlj = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wlj)


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
    )


def _checkout(tmp_path: Path, *tags: str) -> Path:
    """A tiny checkout shaped like the repo, optionally at a tag."""
    work = tmp_path / "checkout"
    (work / "src-tauri").mkdir(parents=True)
    (work / "scripts" / "desktop").mkdir(parents=True)
    shutil.copy(SYNC_VERSION, work / "scripts" / "desktop" / "sync_version.sh")
    shutil.copy(ROOT / "pyproject.toml", work / "pyproject.toml")
    (work / "src-tauri" / "tauri.conf.json").write_text(json.dumps({"version": "0.0.0"}))
    _git(work, "init", "-q")
    _git(work, "add", ".")
    _git(work, "commit", "-q", "-m", "fixture")
    for tag in tags:
        _git(work, "tag", tag)
    return work


def _sync(work: Path, **github: str) -> subprocess.CompletedProcess[str]:
    # Only the GitHub variables given here: these tests also run inside the
    # tag-triggered release workflow, whose own GITHUB_REF_* must not leak in.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GITHUB_REF")}
    return subprocess.run(
        ["bash", "scripts/desktop/sync_version.sh"],
        cwd=work,
        env={**env, **github},
        capture_output=True,
        text=True,
    )


def _synced_version(work: Path, **github: str) -> str:
    result = _sync(work, **github)
    assert result.returncode == 0, result.stderr
    return str(json.loads((work / "src-tauri" / "tauri.conf.json").read_text())["version"])


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_a_release_tag_becomes_the_bundle_version_and_names_latest_json(tmp_path: Path) -> None:
    work = _checkout(tmp_path, "v0.1.1")
    assert _synced_version(work, GITHUB_REF_TYPE="tag", GITHUB_REF_NAME="v0.1.1") == "0.1.1"
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "Coperceive_aarch64.app.tar.gz").write_bytes(b"archive-arm64")
    (assets / "Coperceive_aarch64.app.tar.gz.sig").write_text("c2lnLWFybTY0\n")
    (assets / "Coperceive_0.1.1_x64-setup.exe").write_bytes(b"archive-win")
    (assets / "Coperceive_0.1.1_x64-setup.exe.sig").write_text("c2lnLXdpbg==\n")
    (assets / "Coperceive_0.1.1_amd64.AppImage").write_bytes(b"archive-linux")
    (assets / "Coperceive_0.1.1_amd64.AppImage.sig").write_text("c2lnLWxpbng=\n")
    out = tmp_path / "latest.json"
    argv = [
        "--conf",
        str(work / "src-tauri" / "tauri.conf.json"),
        "--tag",
        "v0.1.1",
        "--assets",
        str(assets),
        "--repo",
        REPO,
        "--out",
        str(out),
        "--require-all",
    ]
    assert wlj.main(argv) == 0
    manifest = json.loads(out.read_text())
    assert manifest["version"] == "0.1.1"
    assert "darwin-x86_64" not in manifest["platforms"]
    assert set(manifest["platforms"].keys()) == {
        "darwin-aarch64",
        "windows-x86_64",
        "linux-x86_64",
    }
    assert manifest["platforms"]["darwin-aarch64"]["url"] == (
        f"https://github.com/{REPO}/releases/download/v0.1.1/Coperceive_aarch64.app.tar.gz"
    )
    assert manifest["platforms"]["darwin-aarch64"]["signature"] == "c2lnLWFybTY0"
    assert manifest["platforms"]["windows-x86_64"]["url"] == (
        f"https://github.com/{REPO}/releases/download/v0.1.1/Coperceive_0.1.1_x64-setup.exe"
    )
    assert manifest["platforms"]["windows-x86_64"]["signature"] == "c2lnLXdpbg=="
    assert manifest["platforms"]["linux-x86_64"]["url"] == (
        f"https://github.com/{REPO}/releases/download/v0.1.1/Coperceive_0.1.1_amd64.AppImage"
    )
    assert manifest["platforms"]["linux-x86_64"]["signature"] == "c2lnLWxpbng="


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_require_all_fails_when_a_platform_is_missing(tmp_path: Path) -> None:
    work = _checkout(tmp_path, "v0.1.1")
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "Coperceive_aarch64.app.tar.gz").write_bytes(b"archive-arm64")
    (assets / "Coperceive_aarch64.app.tar.gz.sig").write_text("c2lnLWFybTY0\n")
    out = tmp_path / "latest.json"
    argv = [
        "--conf",
        str(work / "src-tauri" / "tauri.conf.json"),
        "--tag",
        "v0.1.1",
        "--assets",
        str(assets),
        "--repo",
        REPO,
        "--out",
        str(out),
        "--require-all",
    ]
    assert wlj.main(argv) != 0


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_two_tags_on_one_commit_use_the_tag_that_triggered_the_build(tmp_path: Path) -> None:
    """Gap G2: never guess between tags on the same commit."""
    work = _checkout(tmp_path, "v0.1.1", "v0.1.2")
    for tag in ("v0.1.1", "v0.1.2"):
        assert _synced_version(work, GITHUB_REF_TYPE="tag", GITHUB_REF_NAME=tag) == tag[1:]
    refused = _sync(work)
    assert refused.returncode != 0
    assert "several release tags on HEAD" in refused.stderr, refused.stderr
    # A branch build ignores its branch name and does not guess either.
    assert _sync(work, GITHUB_REF_TYPE="branch", GITHUB_REF_NAME="main").returncode != 0


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_a_tag_that_is_not_a_version_is_refused(tmp_path: Path) -> None:
    work = _checkout(tmp_path)
    for tag in ("v0.1", "vnext", "v1.2.3'; import os; '"):
        result = _sync(work, GITHUB_REF_TYPE="tag", GITHUB_REF_NAME=tag)
        assert result.returncode != 0 and "not a release version" in result.stderr, tag
    assert json.loads((work / "src-tauri" / "tauri.conf.json").read_text())["version"] == "0.0.0"


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_an_untagged_build_reports_the_pyproject_version(tmp_path: Path) -> None:
    """A build that is not at a tag says pyproject's version; one tag on HEAD is that tag."""
    work = _checkout(tmp_path)
    assert _synced_version(work) == "0.1.4"
    one_tag = _checkout(tmp_path / "tagged", "v0.1.5")
    assert _synced_version(one_tag) == "0.1.5"


def test_the_app_polls_the_file_the_release_uploads() -> None:
    conf = json.loads(TAURI_CONF.read_text())
    updater = conf["plugins"]["updater"]
    assert updater["endpoints"] == [
        f"https://github.com/{REPO}/releases/latest/download/latest.json"
    ]
    assert updater["pubkey"].strip()
    # Updater artifacts are switched on only in the release workflow (it has the key).
    assert not conf["bundle"].get("createUpdaterArtifacts")
    workflow = RELEASE_YML.read_text()
    assert 'tags:\n      - "v*"' in workflow
    assert "scripts/desktop/sync_version.sh" in workflow
    assert "--out release-assets/latest.json" in workflow
    assert "files: release-assets/*" in workflow
    # /releases/latest/ skips prereleases: a release the app should see must not be one.
    assert "prerelease: false" in workflow
    assert workflow.index("sync_version.sh") < workflow.index("build_dmg.sh")


def test_the_release_runs_the_tests_before_it_builds() -> None:
    """Gap G4: a tag on a commit whose tests fail must not become a release."""
    workflow = RELEASE_YML.read_text()
    checks = workflow[workflow.index("  checks:") : workflow.index("  build-macos:")]
    steps = ("ruff check", "ruff format --check", "pyright", "pytest", "npx tsc -b", "npm test")
    for step in steps:
        assert step in checks, step
    for job in ("build-macos", "build-windows", "build-linux"):
        build = workflow[workflow.index(f"  {job}:") :]
        assert "needs: checks" in build.split("steps:", 1)[0]
    publish = workflow[workflow.index("  publish-release:") :]
    publish_header = publish.split("steps:", 1)[0]
    assert "needs: [checks, build-macos, build-windows, build-linux]" in publish_header
    # The checks job runs the repository's tests: it must not get write access.
    assert "permissions:\n      contents: read" in checks.split("steps:", 1)[0]


def test_the_release_publish_step_requires_tag_ref() -> None:
    """A manual dispatch or push from a branch must never publish a release."""
    workflow = RELEASE_YML.read_text()
    publish = workflow[workflow.index("  publish-release:") :]
    create_step = publish[publish.index("- name: Create GitHub Release") :]
    if_line = [line.strip() for line in create_step.splitlines() if line.strip().startswith("if:")][
        0
    ]
    assert "github.ref_type == 'tag'" in if_line
    # workflow_dispatch dry_run must default to true so accidental clicks never publish
    dispatch_input = workflow[workflow.index("  workflow_dispatch:") : workflow.index("jobs:")]
    assert "default: true" in dispatch_input


def _if_line(step: str) -> str:
    return [line.strip() for line in step.splitlines() if line.strip().startswith("if:")][0]


def test_a_published_release_and_only_that_dispatches_a_pages_rebuild() -> None:
    """A real release rebuilds the site from main; dry runs and failed publishes do not."""
    workflow = RELEASE_YML.read_text()
    publish = workflow[workflow.index("  publish-release:") : workflow.index("  pages-rebuild:")]
    rebuild = workflow[workflow.index("  pages-rebuild:") :]
    # Runs only after a successful publish, under the publish step's own condition.
    assert "needs: [publish-release]" in rebuild
    create = publish[publish.index("- name: Create GitHub Release") :]
    assert _if_line(rebuild) == _if_line(create)
    # Only this job may dispatch workflows, and it holds nothing else.
    assert [line.strip() for line in workflow.splitlines()].count("actions: write") == 1
    assert "permissions:\n      actions: write\n    steps:" in rebuild
    assert "permissions:\n      contents: write" in publish.split("steps:", 1)[0]
    assert 'gh workflow run pages.yml --ref main --repo "$GITHUB_REPOSITORY"' in rebuild
    assert "GH_TOKEN: ${{ github.token }}" in rebuild
    # pages.yml deploys on a dispatch.
    pages = (ROOT / ".github" / "workflows" / "pages.yml").read_text()
    assert "  workflow_dispatch:" in pages.split("jobs:", 1)[0]
    deploy = pages[pages.index("  deploy:") :]
    assert "github.event_name == 'workflow_dispatch'" in _if_line(deploy)


def test_the_release_builds_run_install_and_smoke_checks_on_all_three_oses() -> None:
    """Every OS release job installs and smoke-tests its packaged artifact before uploading."""
    workflow = RELEASE_YML.read_text()

    macos = workflow[workflow.index("  build-macos:") : workflow.index("  build-windows:")]
    assert "hdiutil attach" in macos
    assert "scripts/desktop/smoke_test.sh" in macos
    # v0.1.3 is Apple Silicon only (ADR 0022): no Intel DMG, no Rosetta smoke.
    assert "arch -x86_64" not in macos
    assert "x86_64-apple-darwin" not in macos
    assert macos.index("smoke_test.sh") < macos.index("actions/upload-artifact@")

    windows = workflow[workflow.index("  build-windows:") : workflow.index("  build-linux:")]
    assert 'ArgumentList "/S" -Wait' in windows
    assert "scripts/desktop/smoke_test_windows.ps1" in windows
    assert "uninstall" in windows.lower()
    assert windows.index("smoke_test_windows.ps1") < windows.index("actions/upload-artifact@")

    linux = workflow[workflow.index("  build-linux:") : workflow.index("  publish-release:")]
    assert "apt-get install -y" in linux
    assert "xvfb-run" in linux
    assert "scripts/desktop/smoke_test_linux.sh" in linux
    assert "dpkg -r" in linux
    assert linux.index("smoke_test_linux.sh") < linux.index("actions/upload-artifact@")


def _appimage_smoke_order(job: str) -> None:
    """The job smoke-tests the .AppImage itself, after the .deb is removed, before upload."""
    step = job.index("- name: Run Linux Smoke Test on the AppImage")
    body = job[step : job.index("- ", step + 2)]
    assert "*.AppImage" in body
    assert 'smoke_test_linux.sh "${APPIMAGE_ABS}"' in body
    assert "xvfb-run" in body
    assert job.index("dpkg -r") < step < job.index("actions/upload-artifact@")


def test_the_release_and_ci_linux_jobs_smoke_test_the_appimage() -> None:
    release = RELEASE_YML.read_text()
    _appimage_smoke_order(
        release[release.index("  build-linux:") : release.index("  publish-release:")]
    )
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    _appimage_smoke_order(ci[ci.index("  desktop-linux:") : ci.index("  desktop-windows:")])
