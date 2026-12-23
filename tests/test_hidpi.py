# SPDX-License-Identifier: Apache-2.0
"""G14 HiDPI tests: app icon multi-resolution layers and DPR-2 synthetic viewer screenshot."""

from __future__ import annotations

import os
import secrets
import struct
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[1]
ICONS_DIR = REPO_ROOT / "src-tauri" / "icons"
FIXTURE_ROOT = REPO_ROOT / "tests" / "fixtures" / "synthetic_scene"
STATIC_DIR = REPO_ROOT / "coperceive" / "app" / "static"


def test_app_icons_contain_all_os_hidpi_sizes() -> None:
    """Verify Tauri v2 required icon sizes for macOS (.icns), Windows (.ico), and Linux (.png)."""
    # Linux PNGs (32, 128, 128@2x=256, 512)
    expected_pngs = {
        "32x32.png": (32, 32),
        "128x128.png": (128, 128),
        "128x128@2x.png": (256, 256),
        "icon.png": (512, 512),
    }
    for name, dims in expected_pngs.items():
        path = ICONS_DIR / name
        assert path.is_file(), f"missing icon {path}"
        with Image.open(path) as img:
            assert img.size == dims, f"{name} size {img.size} != {dims}"
            assert img.mode == "RGBA", f"{name} mode {img.mode} != RGBA"

    # Windows multi-layer ICO (16, 24, 32, 48, 64, 256 for 100/125/150/200 % scaling)
    ico = (ICONS_DIR / "icon.ico").read_bytes()
    _, ico_type, count = struct.unpack("<HHH", ico[:6])
    assert ico_type == 1 and count >= 6
    sizes: set[tuple[int, int]] = set()
    for i in range(count):
        w, h = struct.unpack("<BB", ico[6 + i * 16 : 8 + i * 16])
        sizes.add((w or 256, h or 256))
    for required in [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (256, 256)]:
        assert required in sizes, f"icon.ico missing layer {required}; found {sorted(sizes)}"

    # macOS ICNS Retina chunks (ic11=32@2x, ic12=64@2x, ic13=256@2x, ic14=512@2x, ic10=1024@2x)
    icns = (ICONS_DIR / "icon.icns").read_bytes()
    assert icns[:4] == b"icns"
    pos = 8
    chunks: set[str] = set()
    while pos + 8 <= len(icns):
        chunk_type = icns[pos : pos + 4].decode("latin1")
        chunk_len = struct.unpack(">I", icns[pos + 4 : pos + 8])[0]
        chunks.add(chunk_type)
        pos += max(chunk_len, 8)
    for required_chunk in ("ic11", "ic12", "ic13", "ic14", "ic10"):
        assert required_chunk in chunks, f"icon.icns missing Retina chunk {required_chunk}"


def _bundle_dir() -> Path | None:
    """``COPERCEIVE_WEB_DIST`` when set (and it must hold a build), else the packaged page."""
    wanted = os.environ.get("COPERCEIVE_WEB_DIST")
    if wanted:
        chosen = Path(wanted).expanduser()
        if not (chosen / "index.html").is_file():
            pytest.fail(f"COPERCEIVE_WEB_DIST={wanted} has no index.html")
        return chosen
    return STATIC_DIR if (STATIC_DIR / "index.html").is_file() else None


def test_viewer_renders_crisp_at_dpr_2_synthetic_scene(tmp_path: Path) -> None:
    """Launch viewer on synthetic scene at DPR 2 and verify 2x canvas buffer + 2x PNG screenshot."""
    required = os.environ.get("COPERCEIVE_E2E_REQUIRED") == "1"
    bundle_dir = _bundle_dir()
    if bundle_dir is None:
        if required:
            pytest.fail(f"Web bundle not built at {STATIC_DIR}")
        pytest.skip("Web bundle not built")

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        if required:
            pytest.fail("playwright is required when COPERCEIVE_E2E_REQUIRED=1")
        pytest.skip("playwright not installed")

    token = secrets.token_hex(16)
    token_file = tmp_path / "token.txt"
    token_file.write_text(f"{token}\n", encoding="utf-8")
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
            "--root",
            str(FIXTURE_ROOT),
            "--static",
            str(bundle_dir),
            "--port",
            "0",
            "--port-file",
            str(port_file),
            "--token-file",
            str(token_file),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        port = 0
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            if port_file.is_file():
                text = port_file.read_text(encoding="utf-8").strip()
                if text.startswith("port="):
                    port = int(text.split("=", 1)[1])
                    break
            assert proc.poll() is None, "coperceive serve exited prematurely"
            time.sleep(0.1)
        assert port > 0, "coperceive serve did not write port file"

        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/health",
            headers={"Authorization": f"Bearer {token}"},
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            assert resp.status == 200

        shot_path = tmp_path / "viewer_dpr2.png"
        with sync_playwright() as p:
            browser = p.chromium.launch(
                headless=True,
                args=[
                    "--use-gl=angle",
                    "--use-angle=swiftshader",
                    "--enable-unsafe-swiftshader",
                    "--ignore-gpu-blocklist",
                ],
            )
            try:
                context = browser.new_context(
                    viewport={"width": 1280, "height": 720},
                    device_scale_factor=2,
                )
                page = context.new_page()
                page.goto(f"http://127.0.0.1:{port}/?token={token}", wait_until="domcontentloaded")
                page.wait_for_selector("canvas", timeout=15000)

                # Wait until the 3D canvas has sized its backing buffer at DPR 2.
                metrics: dict[str, Any] = {}
                poll_end = time.monotonic() + 15.0
                while time.monotonic() < poll_end:
                    metrics = page.evaluate(
                        """() => {
                            const c = document.querySelector('canvas');
                            if (!c) return {};
                            return {
                                dpr: window.devicePixelRatio,
                                width: c.width,
                                height: c.height,
                                clientWidth: c.clientWidth,
                                clientHeight: c.clientHeight,
                            };
                        }"""
                    )
                    if (
                        metrics.get("clientWidth", 0) > 0
                        and metrics.get("width", 0) >= metrics.get("clientWidth", 0) * 2 - 2
                    ):
                        break
                    time.sleep(0.2)

                assert metrics.get("dpr") == 2, f"expected DPR 2, got {metrics}"
                cw = int(metrics["clientWidth"])
                ch = int(metrics["clientHeight"])
                assert cw > 0 and ch > 0
                assert abs(int(metrics["width"]) - cw * 2) <= 2, f"canvas width not 2x: {metrics}"
                assert abs(int(metrics["height"]) - ch * 2) <= 2, f"canvas height not 2x: {metrics}"

                page.screenshot(path=str(shot_path))
                context.close()
            finally:
                browser.close()

        assert shot_path.is_file()
        with Image.open(shot_path) as img:
            assert img.size == (2560, 1440), f"DPR 2 screenshot size {img.size} != (2560, 1440)"
            # Verify the screenshot is non-blank (multiple distinct colors).
            colors = img.convert("RGB").getcolors(maxcolors=64)
            assert colors is None or len(colors) > 1, "DPR 2 screenshot appears blank"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
