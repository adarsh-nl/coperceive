# SPDX-License-Identifier: Apache-2.0
"""Tests for the desktop Content Security Policy (G13).

Verifies:
- ``src-tauri/tauri.conf.json`` sets a strict ``app.security.csp`` with no
  ``'unsafe-eval'``, no ``'unsafe-inline'`` in ``script-src``, exact-host
  loopback allowances only, and required structural directives.
- Capabilities files and updater configuration are byte-identical to the
  v0.1.4 base (pinned by SHA-256 and exact values; no git history required).
- ``web/index.html`` contains no inline ``<script>`` or ``<style>`` elements.
- ``src-tauri/src/controller.rs`` does not call JavaScript ``eval(`` in its
  ``build_eval_wrapper``.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TAURI_CONF = ROOT / "src-tauri" / "tauri.conf.json"
DEFAULT_CAP = ROOT / "src-tauri" / "capabilities" / "default.json"
VIEWER_CAP = ROOT / "src-tauri" / "capabilities" / "viewer-window.json"
WEB_INDEX = ROOT / "web" / "index.html"
CONTROLLER_RS = ROOT / "src-tauri" / "src" / "controller.rs"

# Pinned from release/v0.1.4 base fb530b8803bc17021e990875daba4f6bfaba794a; default.json since
# then holds the three notification permissions of the job notifications (pinned by name in
# src-tauri/tests/notification_capability.rs).
EXPECTED_DEFAULT_CAP_SHA256 = "8e2e84a6bb60290b172071a7d669aea456b0b8d8a0213ae044f8611ab9bd4cb0"
EXPECTED_VIEWER_CAP_SHA256 = "177293bcd7553bd50441db29ad501299d06d5bc332058498958ac8b07f5ba570"
EXPECTED_UPDATER_PUBKEY = (
    "dW50cnVzdGVkIGNvbW1lbnQ6IG1pbmlzaWduIHB1YmxpYyBrZXk6IDlBQjI5NEI1NkZDM0M0NDQKUldS"
    "RXhNTnZ0WlN5bXVJWXpKOWIrNHJ6TEdrRkNPYTlxWWFENnIrbkZuQ2VLekk3OXhrN2NoTGEK"
)
EXPECTED_UPDATER_ENDPOINTS = [
    "https://github.com/adarsh-nl/coperceive/releases/latest/download/latest.json"
]


def _parse_csp(csp: str) -> dict[str, list[str]]:
    directives: dict[str, list[str]] = {}
    for raw_part in csp.split(";"):
        part = raw_part.strip()
        if not part:
            continue
        tokens = part.split()
        name = tokens[0].lower()
        assert name not in directives, f"Duplicate CSP directive: {name}"
        directives[name] = tokens[1:]
    return directives


def test_desktop_csp_directives_and_exact_hosts() -> None:
    conf = json.loads(TAURI_CONF.read_text(encoding="utf-8"))
    csp = conf["app"]["security"]["csp"]
    assert isinstance(csp, str) and csp.strip(), "app.security.csp must be a non-empty string"

    directives = _parse_csp(csp)

    # Required structural directives
    assert directives.get("default-src") == ["'self'"]
    assert directives.get("script-src") == ["'self'"]
    assert directives.get("object-src") == ["'none'"]
    assert directives.get("base-uri") == ["'self'"]
    assert directives.get("frame-ancestors") == ["'none'"]
    assert directives.get("form-action") == ["'self'"]
    assert directives.get("style-src") == ["'self'", "'unsafe-inline'"]

    # Forbidden tokens anywhere
    all_tokens = [tok for toks in directives.values() for tok in toks]
    assert "'unsafe-eval'" not in all_tokens, "CSP must never allow 'unsafe-eval'"
    assert "*" not in all_tokens, "CSP must never use bare wildcard '*'"
    for tok in all_tokens:
        assert not tok.startswith("http://*"), f"Wildcard host forbidden: {tok}"
        assert not tok.startswith("https://*"), f"Wildcard host forbidden: {tok}"
        assert not tok.startswith("ws://*"), f"Wildcard host forbidden: {tok}"
        assert not tok.startswith("wss://*"), f"Wildcard host forbidden: {tok}"
        assert "localhost:*" not in tok, f"Use 127.0.0.1:*, not localhost:*: {tok}"

    # Exact-host allowlist checks
    assert directives.get("connect-src") == [
        "'self'",
        "ipc:",
        "http://ipc.localhost",
        "http://127.0.0.1:*",
        "ws://127.0.0.1:*",
    ]
    assert directives.get("img-src") == ["'self'", "data:", "blob:", "http://127.0.0.1:*"]
    assert directives.get("font-src") == ["'self'"]
    assert directives.get("worker-src") == ["'self'", "blob:"]
    assert directives.get("media-src") == ["'self'", "blob:"]


def test_capabilities_and_updater_unchanged() -> None:
    default_sha = hashlib.sha256(DEFAULT_CAP.read_bytes()).hexdigest()
    viewer_sha = hashlib.sha256(VIEWER_CAP.read_bytes()).hexdigest()
    assert default_sha == EXPECTED_DEFAULT_CAP_SHA256, (
        f"default.json changed: expected {EXPECTED_DEFAULT_CAP_SHA256}, got {default_sha}"
    )
    assert viewer_sha == EXPECTED_VIEWER_CAP_SHA256, (
        f"viewer-window.json changed: expected {EXPECTED_VIEWER_CAP_SHA256}, got {viewer_sha}"
    )

    conf = json.loads(TAURI_CONF.read_text(encoding="utf-8"))
    assert conf["app"]["security"]["capabilities"] == ["default", "viewer-window"]
    updater = conf["plugins"]["updater"]
    assert updater["pubkey"] == EXPECTED_UPDATER_PUBKEY
    assert updater["endpoints"] == EXPECTED_UPDATER_ENDPOINTS


def test_web_index_has_no_inline_script_or_style() -> None:
    html = WEB_INDEX.read_text(encoding="utf-8")
    assert not re.search(r"<style\b", html, re.IGNORECASE), (
        "web/index.html must not contain inline <style> tags"
    )
    for match in re.finditer(r"<script\b([^>]*)>(.*?)</script>", html, re.IGNORECASE | re.DOTALL):
        attrs, body = match.group(1), match.group(2)
        assert "src=" in attrs.lower(), (
            f"Inline <script> without src found in web/index.html: {match.group(0)}"
        )
        assert not body.strip(), f"Non-empty inline <script> body found in web/index.html: {body!r}"


def test_controller_eval_wrapper_has_no_js_eval() -> None:
    src = CONTROLLER_RS.read_text(encoding="utf-8")
    assert "pub fn build_eval_wrapper" in src
    assert "await eval(" not in src
