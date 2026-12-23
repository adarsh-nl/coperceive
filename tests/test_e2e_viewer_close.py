# SPDX-License-Identifier: Apache-2.0
"""Tests for L4: waiting on real viewer-close + server-stop state in e2e_desktop.py."""

from __future__ import annotations

import http.server
import importlib.util
import json
import sys
import threading
import time
import urllib.error
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
E2E_SCRIPT = REPO_ROOT / "scripts" / "desktop" / "e2e_desktop.py"


def _load_e2e_module() -> Any:
    spec = importlib.util.spec_from_file_location("e2e_desktop_mod", E2E_SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


class _MockControllerState:
    def __init__(self, secret: str) -> None:
        self.secret = secret
        self.viewer_open = True
        self.server_running = True
        self.close_requested_at: float | None = None
        self.viewer_close_delay_s = 0.0
        self.server_stop_delay_s = 0.0

    def snapshot(self) -> tuple[bool, bool]:
        if self.close_requested_at is not None:
            elapsed = time.monotonic() - self.close_requested_at
            if elapsed >= self.viewer_close_delay_s:
                self.viewer_open = False
            if elapsed >= self.server_stop_delay_s:
                self.server_running = False
        return self.viewer_open, self.server_running


def _start_mock_controller(
    state: _MockControllerState,
) -> tuple[http.server.ThreadingHTTPServer, int]:
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def _check_auth(self) -> bool:
            if self.headers.get("Authorization") != f"Bearer {state.secret}":
                self.send_response(401)
                self.end_headers()
                return False
            return True

        def do_GET(self) -> None:
            if not self._check_auth():
                return
            if self.path == "/viewer-state":
                viewer_open, server_running = state.snapshot()
                body = json.dumps(
                    {"viewer_open": viewer_open, "server_running": server_running}
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self) -> None:
            if not self._check_auth():
                return
            length = int(self.headers.get("Content-Length", "0"))
            if length > 0:
                self.rfile.read(length)
            if self.path == "/close-window":
                state.close_requested_at = time.monotonic()
                body = b'{"closed":true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path == "/eval":
                viewer_open, _ = state.snapshot()
                if viewer_open:
                    # Reproduces L4: /eval targets the dying viewer window and times out with 504.
                    body = b'{"status":"error","error":"no result within 15 s"}'
                    self.send_response(504)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                body = b'{"result":"main-ok"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port


def test_slow_viewer_close_races_without_wait_and_succeeds_with_wait() -> None:
    """Reproduce the L4 race (504 when eval fires before close finishes) and verify the fix."""
    mod = _load_e2e_module()
    state = _MockControllerState("test-secret")
    state.viewer_close_delay_s = 0.25
    state.server_stop_delay_s = 0.35
    server, port = _start_mock_controller(state)
    try:
        ctrl = mod.ControllerClient(port, "test-secret")
        ctrl.close_viewer_window()
        # Calling /eval immediately (like a fixed sleep shorter than close time) hits 504.
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            ctrl.eval_js("document.title")
        assert exc_info.value.code == 504

        # Waiting on real state waits until BOTH viewer_open and server_running are False.
        ctrl.wait_for_viewer_closed(timeout_s=2.0, interval_s=0.02)
        assert state.snapshot() == (False, False)
        assert ctrl.eval_js("document.title") == "main-ok"
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize(
    ("viewer_open", "server_running"),
    [
        (True, False),
        (False, True),
        (True, True),
    ],
)
def test_wait_for_viewer_closed_fails_clearly_when_stuck(
    viewer_open: bool,
    server_running: bool,
) -> None:
    mod = _load_e2e_module()
    state = _MockControllerState("test-secret")
    state.viewer_open = viewer_open
    state.server_running = server_running
    server, port = _start_mock_controller(state)
    try:
        ctrl = mod.ControllerClient(port, "test-secret")
        with pytest.raises(RuntimeError) as exc_info:
            ctrl.wait_for_viewer_closed(timeout_s=0.15, interval_s=0.02)
        msg = str(exc_info.value)
        assert f"viewer_open={viewer_open}" in msg
        assert f"server_running={server_running}" in msg
    finally:
        server.shutdown()
        server.server_close()
