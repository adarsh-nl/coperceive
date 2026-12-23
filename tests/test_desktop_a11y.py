# SPDX-License-Identifier: Apache-2.0
"""Desktop UI accessibility (G12): axe-core across screens (light/dark) and keyboard paths."""

from __future__ import annotations

import functools
import http.server
import json
import os
import re
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
AXE_PATH = REPO_ROOT / "web" / "node_modules" / "axe-core" / "axe.min.js"

TAURI_INIT_JS = r"""
(() => {
  const savedServers = [
    {
      id: "srv-1",
      schema_version: 1,
      profile: {
        name: "synthetic-hpc",
        ssh_alias: "hpc.example.test",
        host: "hpc.example.test",
        user: "researcher",
        data_roots: ["/scratch/coperceive/data"],
        scratch_template: "/scratch/coperceive/tmp/{job}",
        results_root: "/scratch/coperceive/results",
        code_roots: ["/scratch/coperceive/code"],
        scheduler: "slurm",
        defaults: {
          partition: "main-cpu",
          account: null,
          qos: null,
          gres: null,
          time_limit: "01:00:00",
          memory: "8G",
          cpus_per_task: 4,
        },
        environment: {
          kind: "none",
          modules: [],
          interpreter: null,
          container_image: null,
          coperceive_command: ["coperceive"],
          wheelhouse: null,
          compute_has_internet: false,
        },
        notes: null,
      },
      discovered: null,
      last_tested: null,
      last_ok: true,
    },
  ];
  window.__COPERCEIVE_DESKTOP__ = true;
  window.__COPERCEIVE_OPENED_SCENES__ = [];
  window.__TAURI_EVENT_PLUGIN_INTERNALS__ = { unregisterListener: () => {} };
  window.__TAURI_INTERNALS__ = {
    transformCallback: () => 0,
    metadata: { currentWindow: { label: "main" }, currentWebview: { label: "main" } },
    invoke: async (cmd, args) => {
      if (cmd === "plugin:event|listen") return 0;
      if (cmd === "plugin:event|unlisten") return null;
      if (cmd === "plugin:app|version") return "0.1.4";
      if (cmd === "get_persistent_state") {
        return {
          recent_roots: ["/tmp/synth-dataset"],
          library_root: "/tmp/synth-library",
          welcome_card_dismissed: false,
          auto_download_updates: true,
          theme_override: window.__AUDIT_THEME__ || "dark",
        };
      }
      if (cmd === "update_persistent_state") return null;
      if (cmd === "get_storage_info") {
        return {
          library_root: "/tmp/synth-library",
          is_configured: true,
          volume_name: "Synthetic",
          total_bytes: 50000000000,
          free_bytes: 25000000000,
          used_bytes: 12000000,
          scene_count: 1,
        };
      }
      if (cmd === "get_library_scenes") {
        return [
          {
            scene_id: "synth_001",
            path: "/tmp/synth-library/synth_001",
            dataset: "synthetic",
            dataset_name: "synthetic",
            town: "Town01",
            duration_s: 5.0,
            sample_count: 50,
            rate_hz: 10.0,
            agent_count: 2,
            agents: [
              {
                agent_id: "ego",
                agent_type: "vehicle",
                display_name: "Ego",
                cameras: 2,
                lidars: 1,
              },
              {
                agent_id: "rsu",
                agent_type: "infrastructure",
                display_name: "RSU",
                cameras: 1,
                lidars: 1,
              },
            ],
            sensor_modalities: ["lidar", "camera"],
            size_bytes: 12000000,
            valid: true,
            status: "ready",
            issues: [],
            has_thumbnail: false,
          },
        ];
      }
      if (cmd === "list_server_profiles") return savedServers;
      if (cmd === "save_server_profile") {
        const p = args?.profile || args;
        const entry = {
          id: `srv-${savedServers.length + 1}`,
          schema_version: 1,
          profile: p,
          discovered: null,
          last_tested: null,
          last_ok: null,
        };
        savedServers.push(entry);
        return entry;
      }
      if (cmd === "list_ssh_config_hosts") return ["hpc.example.test"];
      if (cmd === "list_run_history") return [];
      if (cmd === "list_pipeline_options") return [];
      if (cmd === "dataset_catalog") return [];
      if (cmd === "list_carla_maps") return { maps: [], root: "/tmp/maps" };
      if (cmd === "get_plugin_python_setting") return null;
      if (cmd === "get_about_info" || cmd === "about_info") {
        return {
          version: "0.1.4-test",
          commit: "0000000",
          os: "linux",
          arch: "x86_64",
          data_dir: "/tmp/coperceive-data",
          log_dir: "/tmp/coperceive-logs",
        };
      }
      if (cmd === "check_desktop_update") {
        return {
          available: true,
          version: "0.1.5",
          current_version: "0.1.4",
          date: "2026-12-22",
          notes: "Synthetic release notes for accessibility audit.",
          downloaded: false,
        };
      }
      if (cmd === "start_local") {
        window.__COPERCEIVE_OPENED_SCENES__.push(args);
        return {
          origin: "http://127.0.0.1:49999",
          token: "synth-token",
          server_version: "0.1.4",
          data_root: args?.dataRoot || "/tmp/synth-library",
          target_type: "local",
        };
      }
      if (cmd === "inspect_folder") {
        return {
          path: args?.path || "/tmp/synth-dataset",
          kind: "library",
          scene_ids: ["synth_001"],
          modalities: ["lidar", "camera"],
          total_bytes: 12000000,
          problems: [],
        };
      }
      if (cmd === "startup_crash") return null;
      return null;
    },
  };
})();
"""


def _web_dist() -> Path:
    env_dist = os.environ.get("COPERCEIVE_WEB_DIST")
    if env_dist:
        return Path(env_dist)
    return REPO_ROOT / "coperceive" / "app" / "static"


def _require_or_skip(reason: str) -> None:
    if os.environ.get("COPERCEIVE_E2E_REQUIRED") == "1":
        pytest.fail(reason)
    pytest.skip(reason)


@pytest.fixture(scope="module")
def desktop_server_url() -> Iterator[str]:
    dist = _web_dist()
    if not (dist / "index.html").is_file():
        _require_or_skip(f"Built web bundle not found at {dist}")
    if not AXE_PATH.is_file():
        _require_or_skip(f"axe-core not installed at {AXE_PATH}")

    class QuietHandler(http.server.SimpleHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    handler = functools.partial(QuietHandler, directory=str(dist))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.shutdown()
        server.server_close()


def _axe_serious_violations(page: Any) -> list[dict[str, object]]:
    page.evaluate(AXE_PATH.read_text(encoding="utf-8"))
    report = cast(
        dict[str, object],
        page.evaluate(
            """() => axe.run({
                runOnly: { type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'] }
            })"""
        ),
    )
    out: list[dict[str, object]] = []
    raw_violations = report.get("violations", [])
    if not isinstance(raw_violations, list):
        raise AssertionError("axe violations missing")
    for item in cast(list[object], raw_violations):
        if isinstance(item, dict):
            row = cast(dict[str, object], item)
            if row.get("impact") in {"serious", "critical"}:
                out.append(
                    {
                        "id": row.get("id"),
                        "impact": row.get("impact"),
                        "help": row.get("help"),
                        "nodes": [
                            cast(dict[str, object], n).get("target")
                            for n in cast(list[object], row.get("nodes", []))[:3]
                            if isinstance(n, dict)
                        ],
                    }
                )
    return out


def _open_desktop_page(browser: Any, base_url: str, theme: str) -> tuple[Any, Any]:
    ctx = browser.new_context(viewport={"width": 1280, "height": 840}, color_scheme=theme)
    ctx.add_init_script(f"window.__AUDIT_THEME__ = {json.dumps(theme)};")
    ctx.add_init_script(TAURI_INIT_JS)
    page = ctx.new_page()

    def _fulfill_latest_json(route: Any) -> None:
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(
                {
                    "version": "0.1.5",
                    "notes": "Synthetic release notes for G12.",
                    "pub_date": "2026-12-22T00:00:00Z",
                    "platforms": {},
                }
            ),
        )

    page.route("**/latest.json", _fulfill_latest_json)
    page.goto(f"{base_url}/#/connect", wait_until="networkidle")
    page.wait_for_timeout(400)
    page.evaluate(f"document.documentElement.dataset.theme = {json.dumps(theme)};")
    page.wait_for_timeout(100)
    return ctx, page


@pytest.mark.parametrize("theme", ["dark", "light"])
def test_desktop_screens_have_zero_serious_axe_violations(
    desktop_server_url: str,
    theme: str,
) -> None:
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        _require_or_skip(f"Playwright unavailable: {exc}")
        return

    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx, page = _open_desktop_page(browser, desktop_server_url, theme)
        try:
            screens: list[tuple[str, list[dict[str, object]]]] = [
                ("Library", _axe_serious_violations(page)),
            ]
            for sname, role, pat in [
                ("GetData", "tab", re.compile(r"^Get\s*Data", re.I)),
                ("OpenFolder", "tab", re.compile(r"^Open\s*Folder", re.I)),
                ("Servers", "button", re.compile(r"^Servers\b", re.I)),
                ("NewEvaluation", "button", re.compile(r"^New\s*evaluation", re.I)),
                ("RunHistory", "button", re.compile(r"^Run\s*history", re.I)),
            ]:
                btn = page.get_by_role(role, name=pat).first
                assert btn.is_visible(), f"Sidebar control for {sname} not visible"
                btn.click()
                page.wait_for_timeout(200)
                screens.append((sname, _axe_serious_violations(page)))

            settings_btn = page.locator('button[aria-label^="Settings"]').first
            assert settings_btn.is_visible()
            settings_btn.click()
            page.wait_for_timeout(200)
            screens.append(("Settings", _axe_serious_violations(page)))
            page.keyboard.press("Escape")
            page.wait_for_timeout(150)

            failures = [(name, viols) for name, viols in screens if viols]
            assert not failures, f"axe serious/critical violations ({theme}): {failures}"
        finally:
            ctx.close()
            browser.close()


def test_desktop_keyboard_paths_and_dialog_focus_trap(desktop_server_url: str) -> None:
    """Verify keyboard-only paths: open scene, add server profile, Settings/About + focus trap."""
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        _require_or_skip(f"Playwright unavailable: {exc}")
        return

    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx, page = _open_desktop_page(browser, desktop_server_url, "dark")
        try:
            # 1. Keyboard path: add a server profile from sidebar via Enter.
            add_srv = page.get_by_role("button", name="New server profile")
            add_srv.focus()
            assert add_srv.evaluate("el => el === document.activeElement")
            page.keyboard.press("Enter")
            page.wait_for_timeout(250)
            assert page.locator("input").count() >= 1, "Server editor inputs not rendered"

            # 2. Keyboard path: Settings -> About + modal focus trap + return focus on Escape.
            settings_btn = page.locator('button[aria-label^="Settings"]').first
            settings_btn.focus()
            page.keyboard.press("Enter")
            page.wait_for_timeout(200)
            dialog = page.get_by_role("dialog", name="Settings")
            assert dialog.is_visible(), "Settings dialog did not open via Enter"
            assert "0.1.4" in dialog.inner_text(), "Version / About line missing in Settings dialog"

            # Focus must be inside the Settings dialog and stay trapped on Shift+Tab / Tab.
            assert page.evaluate(
                '() => document.querySelector(\'[role="dialog"][aria-label="Settings"]\')'
                ".contains(document.activeElement)"
            ), "Initial focus was not moved into Settings dialog"
            page.keyboard.press("Shift+Tab")
            assert page.evaluate(
                '() => document.querySelector(\'[role="dialog"][aria-label="Settings"]\')'
                ".contains(document.activeElement)"
            ), "Shift+Tab escaped the Settings dialog focus trap"
            page.keyboard.press("Tab")
            assert page.evaluate(
                '() => document.querySelector(\'[role="dialog"][aria-label="Settings"]\')'
                ".contains(document.activeElement)"
            ), "Tab escaped the Settings dialog focus trap"

            # Escape closes the Settings dialog and restores focus to the Settings button.
            page.keyboard.press("Escape")
            page.wait_for_timeout(150)
            assert dialog.count() == 0, "Escape did not close Settings dialog"
            assert settings_btn.evaluate("el => el === document.activeElement"), (
                "Closing Settings dialog did not restore focus to Settings button"
            )

            # 3. Keyboard path: navigate back to Library tab and open a scene via Enter.
            lib_tab = page.get_by_role("tab", name=re.compile(r"^Library", re.I)).first
            lib_tab.focus()
            page.keyboard.press("Enter")
            page.wait_for_timeout(200)
            open_btn = page.get_by_role("button", name="Open scene synth_001")
            open_btn.focus()
            assert open_btn.evaluate("el => el === document.activeElement")
            page.keyboard.press("Enter")
            page.wait_for_timeout(200)
            opened = page.evaluate("() => window.__COPERCEIVE_OPENED_SCENES__.length")
            assert opened >= 1, "Pressing Enter on Open scene did not invoke start_local"
        finally:
            ctx.close()
            browser.close()
