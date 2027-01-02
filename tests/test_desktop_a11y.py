# SPDX-License-Identifier: Apache-2.0
"""Desktop UI in a browser: accessibility (G12: axe-core across screens in light and dark, keyboard
paths), and the real-app test's own JavaScript on the real server form."""

from __future__ import annotations

import functools
import http.server
import json
import os
import re
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal, cast

import pytest
from scripts.desktop.e2e_desktop import step_5h_hpc_input_autocap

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


# A built-in run in Run history whose capsule the cluster builds. The capsule is synthetic and
# has the shape `coperceive repro export --capsule --allow-no-job-spec` gives a run the app
# submitted: no job, scored, two scenes.
CAPSULE_INIT_JS = r"""
(() => {
  const hex = (digit, length) => digit.repeat(length);
  const plan = "plan-1790000000-aabbccddeeff";
  const capsule = {
    schema: "coperceive-repro-card",
    schema_version: 2,
    id: "card-0123456789ab",
    coperceive: { version: "0.2.0", git_commit: hex("a", 40) },
    dataset: { id: "v2xset", version: null, manifest_sha256: null },
    metrics: { source: "coperceive eval run", authoritative: true },
    experiment: {
      id: "exp-0123456789ab",
      dataset: { id: "v2xset", version: null, manifest_sha256: null, adapter: null },
      split: { name: "test", scene_count: 2, scene_ids: ["scene-a", "scene-b"],
               scene_ids_sha256: hex("b", 64), listing_sha256: null },
      model: { plugin: "opencood", plugin_version: null, key: "fusion-net",
               manifest_sha256: hex("d", 64), code: null },
      checkpoint: { file_name: "net.pth", sha256: hex("f", 64), md5: hex("1", 32),
                    size_bytes: 2048 },
      config: { base_sha256: null, overrides: [] },
      eval: { preset: null, protocol: "default", config_sha256: hex("3", 64) },
      fault: null,
      seeds: { fault: null, model: null },
    },
    run: {
      run_id: plan, status: "complete",
      scheduler: { kind: "slurm", job_id: "4242", array_task_id: null },
      hardware: { gpu: null },
      code: { coperceive_commit: null, plugin_commit: hex("4", 40) },
      counts: { scenes: 2, frames_run: 20, cache_hits: 0, boxes_written: 99 },
      outputs: { boxes: [{ scene_id: "scene-a", sha256: hex("5", 64), rows: 50 }] },
    },
    job: null,
    results: { summary: { source: "coperceive eval run", criterion: "iou_bev",
      ranking_scope: "per_frame", gt_scope: "connected_union", run_status: "complete",
      scenes_evaluated: 2,
      rows: [{ agent_id: null, source: null,
               scores: [{ threshold: 0.5, map_all: 0.5, map_model: 0.5, classes: [] }] }] } },
    unknown: ["experiment.split.listing_sha256", "job", "run.hardware.gpu"],
  };
  const text = JSON.stringify(capsule, null, 2) + "\n";
  const command =
    "coperceive repro export " + plan + " --capsule --root /data/scenes/test --predictions " +
    "/data/results/runs/" + plan + " --time-limit 01:00:00 --allow-no-job-spec --stdout";
  const entry = {
    job_id: "4242", plan_id: plan, state: "completed", active: false, elapsed: "00:10:00",
    time_limit: "01:00:00", partition: null, started: "2026-12-01T10:00:00",
    ended: "2026-12-01T10:10:00", plan_available: true, eval_protocol: "default",
  };
  window.__capsuleText = text;
  window.__capsuleCommand = command;
  window.__capsuleCalls = [];
  const base = window.__TAURI_INTERNALS__.invoke;
  window.__TAURI_INTERNALS__.invoke = async (cmd, args) => {
    window.__capsuleCalls.push({ cmd, args });
    if (cmd === "list_run_history") return [entry];
    if (cmd === "capsule_command") return { builtin: true, command };
    if (cmd === "preview_capsule") return { text, schema_version: 2 };
    if (cmd === "pick_save_path") return "/tmp/capsule.json";
    if (cmd === "save_exported_file") return "/tmp/capsule.json";
    return base(cmd, args);
  };
})();
"""


def test_run_history_capsule_panel_by_keyboard(desktop_server_url: str) -> None:
    """Show capsule on a finished built-in run: the exact command is confirmed first (focus on
    Cancel, Escape runs nothing), the capsule is shown in plain language as a named region, and
    Save writes the exporter's text unchanged. Keyboard only, no serious axe finding."""
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        _require_or_skip(f"Playwright unavailable: {exc}")
        return

    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context(viewport={"width": 1280, "height": 840}, color_scheme="dark")
        ctx.add_init_script("window.__AUDIT_THEME__ = 'dark';")
        ctx.add_init_script(TAURI_INIT_JS)
        ctx.add_init_script(CAPSULE_INIT_JS)
        page = ctx.new_page()

        def calls(name: str) -> list[dict[str, Any]]:
            found = page.evaluate("() => window.__capsuleCalls")
            return [call for call in cast(list[dict[str, Any]], found) if call["cmd"] == name]

        def active() -> str:
            script = "() => document.activeElement?.textContent?.trim() ?? ''"
            return cast(str, page.evaluate(script))

        try:
            page.goto(f"{desktop_server_url}/#/connect", wait_until="networkidle")
            page.get_by_role("button", name=re.compile(r"^Run\s*history", re.I)).first.click()
            show = page.get_by_role("button", name="Show capsule")
            show.wait_for(timeout=10000)
            dialog = page.get_by_role("alertdialog")

            # Escape on the confirmation runs nothing and gives the focus back.
            show.focus()
            page.keyboard.press("Enter")
            dialog.wait_for(timeout=5000)
            assert active() == "Cancel"
            assert page.evaluate("() => window.__capsuleCommand") in dialog.inner_text()
            assert calls("capsule_command")[0]["args"]["timeLimit"] == "01:00:00"
            page.keyboard.press("Escape")
            dialog.wait_for(state="detached", timeout=5000)
            assert calls("preview_capsule") == []
            assert active() == "Show capsule"

            # Confirmed with the keyboard: the command on screen is the one sent back.
            page.keyboard.press("Enter")
            dialog.wait_for(timeout=5000)
            page.keyboard.press("Tab")
            assert active() == "Build capsule"
            page.keyboard.press("Enter")
            region = page.get_by_role("region", name="Capsule")
            region.wait_for(timeout=5000)
            sent = calls("preview_capsule")
            assert len(sent) == 1
            assert sent[0]["args"]["command"] == page.evaluate("() => window.__capsuleCommand")
            shown = region.inner_text()
            for line in (
                "What ran",
                "Model fusion-net of the opencood plugin.",
                "Checkpoint net.pth, 2.0 KiB.",
                "Slurm job 4242.",
                "Mean AP over all classes and outputs: 0.500 at BEV IoU 0.5.",
                "cannot run it again",
                "Not recorded, and left blank in the file",
                "The job the run was submitted with was not recorded.",
                "The GPU the run used was not recorded.",
            ):
                assert line in shown, f"{line!r} not in the panel:\n{shown}"
            assert dialog.count() == 0

            # Save, by keyboard: the exporter's text byte for byte, under the capsule's id.
            save = region.get_by_role("button", name="Save capsule")
            save.focus()
            page.keyboard.press("Enter")
            page.get_by_role("status").filter(has_text="Saved the capsule.").wait_for(timeout=5000)
            assert calls("pick_save_path")[0]["args"]["defaultName"] == (
                "capsule-card-0123456789ab.json"
            )
            written = page.evaluate(
                """() => {
                  const call = window.__capsuleCalls.find((c) => c.cmd === 'save_exported_file');
                  return new TextDecoder().decode(new Uint8Array(call.args.bytes));
                }"""
            )
            assert written == page.evaluate("() => window.__capsuleText")

            for theme in ("dark", "light"):
                page.evaluate(f"document.documentElement.dataset.theme = {json.dumps(theme)};")
                page.wait_for_timeout(100)
                violations = _axe_serious_violations(page)
                assert violations == [], f"axe serious/critical violations ({theme}): {violations}"
        finally:
            ctx.close()
            browser.close()


# Run history with one finished run of a saved plan, a synthetic capsule file whose job
# `coperceive experiment plan` would have written, and what the app's rerun commands answer.
# Every value is synthetic; nothing reaches a cluster.
RERUN_INIT_JS = r"""
(() => {
  const hex = (digit, length) => digit.repeat(length);
  const plan = "plan-1790000000-aabbccddeeff";
  const fresh = "plan-1790000001-112233445566";
  const capsule = {
    schema: "coperceive-repro-card", schema_version: 2, id: "card-0123456789ab",
    coperceive: { version: "0.2.0", git_commit: hex("a", 40) },
    dataset: { id: "v2xset", version: null, manifest_sha256: null },
    metrics: { source: "coperceive eval run", authoritative: true },
    experiment: {
      id: "exp-0123456789ab",
      dataset: { id: "v2xset", version: null, manifest_sha256: null, adapter: null },
      split: { name: "test", scene_count: 2, scene_ids: null, scene_ids_sha256: null,
               listing_sha256: hex("c", 64) },
      model: { plugin: "opencood", plugin_version: null, key: "fusion-net",
               manifest_sha256: hex("d", 64), code: null },
      checkpoint: { file_name: "net.zip", sha256: hex("f", 64), md5: hex("1", 32),
                    size_bytes: 2048 },
      config: { base_sha256: null, overrides: [] },
      eval: { preset: null, protocol: "default", config_sha256: hex("3", 64) },
      fault: null, seeds: { fault: null, model: null },
    },
    run: { run_id: "run-a", status: "complete",
           scheduler: { kind: "slurm", job_id: "4242", array_task_id: null },
           hardware: { gpu: null }, code: { coperceive_commit: null, plugin_commit: null },
           counts: { scenes: 2, frames_run: 20, cache_hits: 0, boxes_written: 99 },
           outputs: { boxes: [] } },
    job: { kind: "model-run", run_id: "run-a", model: "fusion-net" },
    results: { summary: null },
    unknown: [],
  };
  const bindings = [
    { name: "manifest", kind: "file", file_name: "model.yaml",
      from_profile: "The plugin manifest that the cluster's model list names." },
    { name: "scenes", kind: "dir", file_name: "test", from_profile: null },
    { name: "out", kind: "dir", file_name: "predictions",
      from_profile: "A new run folder under the profile's results folder, named after " +
        "the new plan." },
    { name: "option-checkpoint", kind: "file", file_name: "net.zip", from_profile: null },
  ];
  const options = { walltime: "00:20:00", cpus_per_task: 8, account: null, qos: null,
                    gres: "gpu:typea:1", constraint: null };
  const script = "#!/bin/bash\n#SBATCH --job-name=coperceive-run-" + fresh +
    "\n#SBATCH --partition=cpu-a\n#SBATCH --time=00:20:00\nset -euo pipefail\n";
  const sameScript = "#!/bin/bash\n#SBATCH --job-name=coperceive-run-" + plan +
    "\n#SBATCH --time=01:00:00\nset -euo pipefail\n";
  const entry = {
    job_id: "4242", plan_id: plan, state: "timeout", active: false, elapsed: "01:00:00",
    time_limit: "01:00:00", partition: null, started: "2026-12-01T10:00:00",
    ended: "2026-12-01T11:00:00", plan_available: true, eval_protocol: "default",
  };
  // A completed run of another plan: every scene has its boxes, so its plan is not offered.
  const completed = { ...entry, job_id: "4241", plan_id: "plan-1789999999-aabbccddeeff",
                      state: "completed", elapsed: "00:30:00" };
  // What the app says of the script and the job spec it writes with each of the two.
  const scriptNote = "The script is the recorded one but for the plan id " +
    "(script_sha256 agrees).";
  const spec = (id) => ({
    job_spec: JSON.stringify({ run_id: id, model: "<b>fusion-net</b>" }, null, 2) + "\n",
    job_spec_path: "/data/results/runs/" + id + "/.slurm/" + id + ".job.json",
    job_spec_note: "",
  });
  window.__scriptNote = scriptNote;
  window.__jobSpecs = [spec(fresh).job_spec, spec(plan).job_spec];
  window.__rerunScript = script;
  window.__sameScript = sameScript;
  window.__rerunOptions = options;
  window.__rerunCalls = [];
  const base = window.__TAURI_INTERNALS__.invoke;
  window.__TAURI_INTERNALS__.invoke = async (cmd, args) => {
    window.__rerunCalls.push({ cmd, args });
    if (cmd === "list_run_history") return [entry, completed];
    if (cmd === "pick_capsule_file") return "/tmp/capsule-card-0123456789ab.json";
    if (cmd === "import_capsule") {
      if (window.__importRefusal) throw window.__importRefusal;
      return { path: args.path, text: JSON.stringify(capsule, null, 2) + "\n",
               rerun: { capsule_id: capsule.id, rerun_of: "run-a", plugin: "opencood",
                        model: "fusion-net", bindings } };
    }
    if (cmd === "plan_capsule_rerun") {
      return { capsule_id: capsule.id, rerun_of: "run-a", plan_id: fresh, options,
               preview: { plan_id: fresh, job_name: "coperceive-run-" + fresh,
                          partition: "cpu-a", walltime: "00:20:00", cpus_per_task: 8,
                          gres: "gpu:typea:1", constraint: null, script,
                          preview_hash: "00000000000000aa", ...spec(fresh) },
               script_note: scriptNote,
               notes: ["model.manifest_sha256 is not checked when the app plans the run; " +
                       "coperceive repro rerun on the cluster checks or notes it"] };
    }
    if (cmd === "preview_submission") {
      return { plan_id: plan, job_name: "coperceive-run-" + plan, partition: "cpu-a",
               walltime: args.options.walltime, cpus_per_task: null, gres: null,
               constraint: null, script: sameScript, preview_hash: "00000000000000bb",
               ...spec(plan) };
    }
    if (cmd === "submit_run_plan") {
      return { job_id: args.planId === fresh ? "4343" : "4344", state: "pending",
               queue_reason: "Priority", plan_id: args.planId };
    }
    if (cmd === "jobs_of_same_run") return [];
    return base(cmd, args);
  };
})();
"""


# A submission's confirm button waits for the scheduler's answer about a job of the same run.
CONFIRM_ANSWERED = """
() => document.querySelector('[role="alertdialog"] .c-confirm-actions button:last-child')
  ?.disabled === false
"""


def _open_rerun_page(p: Any, url: str) -> tuple[Any, Any, Any]:
    browser = p.chromium.launch()
    ctx = browser.new_context(viewport={"width": 1280, "height": 900}, color_scheme="dark")
    ctx.add_init_script("window.__AUDIT_THEME__ = 'dark';")
    ctx.add_init_script(TAURI_INIT_JS)
    ctx.add_init_script(RERUN_INIT_JS)
    page = ctx.new_page()
    page.goto(f"{url}/#/connect", wait_until="networkidle")
    page.get_by_role("button", name=re.compile(r"^Run\s*history", re.I)).first.click()
    return browser, ctx, page


HISTORY_FAILS_INIT_JS = r"""
(() => {
  window.__historyFails = true;
  const base = window.__TAURI_INTERNALS__.invoke;
  window.__TAURI_INTERNALS__.invoke = async (cmd, args) => {
    if (cmd === "list_run_history" && window.__historyFails) throw "The server did not answer";
    return base(cmd, args);
  };
})();
"""


@pytest.mark.parametrize("theme", ["dark", "light"])
def test_run_history_that_cannot_be_read_says_so_and_is_read_again_by_keyboard(
    desktop_server_url: str, theme: Literal["dark", "light"]
) -> None:
    """A failed read of the runs gives the reason instead of "Loading submitted runs…" for
    good, without a serious axe finding; Try again reads the list once more."""
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        _require_or_skip(f"Playwright unavailable: {exc}")
        return

    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context(viewport={"width": 1280, "height": 840}, color_scheme=theme)
        ctx.add_init_script(f"window.__AUDIT_THEME__ = {json.dumps(theme)};")
        ctx.add_init_script(TAURI_INIT_JS)
        ctx.add_init_script(HISTORY_FAILS_INIT_JS)
        page = ctx.new_page()
        try:
            page.goto(f"{desktop_server_url}/#/connect", wait_until="networkidle")
            page.evaluate(f"document.documentElement.dataset.theme = {json.dumps(theme)};")
            page.get_by_role("button", name=re.compile(r"^Run\s*history", re.I)).first.click()
            alert = page.get_by_role("alert").filter(has_text="The server did not answer")
            alert.wait_for(timeout=10000)
            assert page.get_by_text("Loading submitted runs").count() == 0
            assert alert.inner_text() == (
                "The runs on synthetic-hpc could not be read. The server did not answer. "
                "You can try again, or check the server under Servers."
            )
            violations = _axe_serious_violations(page)
            assert violations == [], f"axe serious/critical violations ({theme}): {violations}"

            page.evaluate("window.__historyFails = false")
            page.get_by_role("button", name="Try again").focus()
            page.keyboard.press("Enter")
            page.get_by_text("No submitted runs in the last 30 days").wait_for(timeout=5000)
            assert alert.count() == 0
        finally:
            ctx.close()
            browser.close()


def _calls(page: Any, name: str) -> list[dict[str, Any]]:
    found = cast(list[dict[str, Any]], page.evaluate("() => window.__rerunCalls"))
    return [call for call in found if call["cmd"] == name]


def _active(page: Any) -> str:
    return cast(str, page.evaluate("() => document.activeElement?.textContent?.trim() ?? ''"))


def test_run_history_reruns_a_capsule_by_keyboard(desktop_server_url: str) -> None:
    """Run again from a capsule: the file is opened and its job's names are shown, a path is
    asked for each name the profile does not give (nothing is planned before every one has
    one), the paths are sent as typed, and the exact script is confirmed in the shared dialog
    (focus on Cancel, Escape submits nothing) before the one submission. Keyboard only."""
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        _require_or_skip(f"Playwright unavailable: {exc}")
        return

    with sync_playwright() as p:
        browser, ctx, page = _open_rerun_page(p, desktop_server_url)
        try:
            # The run list has loaded, so the toolbar's server profile is chosen.
            page.get_by_role("button", name="Re-run with same plan").wait_for(timeout=10000)
            start = page.get_by_role("button", name="Run again from a capsule…")
            start.focus()
            page.keyboard.press("Enter")
            region = page.get_by_role("region", name="Run again from a capsule")
            choose = region.get_by_role("button", name="Choose capsule…")
            choose.focus()
            page.keyboard.press("Enter")
            scenes = region.get_by_label(re.compile(r"Path on the cluster for scenes"))
            scenes.wait_for(timeout=5000)
            assert _calls(page, "import_capsule")[0]["args"] == {
                "path": "/tmp/capsule-card-0123456789ab.json"
            }
            shown = region.inner_text()
            for line in (
                "Capsule card-0123456789ab: model fusion-net of the opencood plugin, run run-a.",
                "It records the planned job, so the same job script can be written again",
                "manifest: The plugin manifest that the cluster's model list names.",
                "out: A new run folder under the profile's results folder",
                "(a folder, named test when the job was planned)",
            ):
                assert line in shown, f"{line!r} not in the panel:\n{shown}"
            plan = region.get_by_role("button", name="Plan the rerun")
            assert plan.is_disabled()
            hostile = '/data/te st/it\'s "q" $HOME `id` -x é'
            scenes.focus()
            page.keyboard.insert_text(f"  {hostile}  ")
            assert plan.is_disabled()
            assert "Still to give: option-checkpoint." in region.inner_text()
            region.get_by_label(re.compile(r"Path on the cluster for option-checkpoint")).focus()
            page.keyboard.insert_text("/data/ckpt/net.zip")
            assert plan.is_enabled()
            plan.focus()
            page.keyboard.press("Enter")
            submit = region.get_by_role("button", name="Submit rerun…")
            submit.wait_for(timeout=5000)
            (sent,) = _calls(page, "plan_capsule_rerun")
            assert sent["args"] == {
                "profileId": "srv-1",
                "path": "/tmp/capsule-card-0123456789ab.json",
                "bindings": {"scenes": hostile, "option-checkpoint": "/data/ckpt/net.zip"},
            }
            assert "Planned as plan-1790000001-112233445566, a new run of run-a." in (
                region.inner_text()
            )
            assert "model.manifest_sha256 is not checked" in region.inner_text()
            note = page.evaluate("() => window.__scriptNote")
            assert note in region.inner_text()

            # The dialog: focus on Cancel, the exact script, Escape submits nothing.
            dialog = page.get_by_role("alertdialog")
            submit.focus()
            page.keyboard.press("Enter")
            dialog.wait_for(timeout=5000)
            assert _active(page) == "Cancel"
            assert page.evaluate("() => window.__rerunScript").strip() in dialog.inner_text()
            details = dialog.get_by_label("Details", exact=True)
            assert note in details.inner_text()
            written = details.get_by_label("Job spec", exact=True)
            assert written.text_content() == page.evaluate("() => window.__jobSpecs[0]")
            page.keyboard.press("Escape")
            dialog.wait_for(state="detached", timeout=5000)
            assert _calls(page, "submit_run_plan") == []
            assert _active(page) == "Submit rerun…"

            page.keyboard.press("Enter")
            dialog.wait_for(timeout=5000)
            page.wait_for_function(CONFIRM_ANSWERED, timeout=5000)
            page.keyboard.press("Tab")
            assert _active(page) == "Submit job"
            page.keyboard.press("Enter")
            page.get_by_role("status").filter(has_text="Submitted as job 4343").wait_for(
                timeout=5000
            )
            (submitted,) = _calls(page, "submit_run_plan")
            assert submitted["args"] == {
                "profileId": "srv-1",
                "planId": "plan-1790000001-112233445566",
                "options": page.evaluate("() => window.__rerunOptions"),
                "previewHash": "00000000000000aa",
                "confirmed": True,
            }

            # A path edited after the submission: the new plan has its own Submit button and
            # the page no longer says it was submitted.
            region.get_by_label(re.compile(r"Path on the cluster for option-checkpoint")).focus()
            page.keyboard.press("End")
            page.keyboard.insert_text("-2.zip")
            assert region.get_by_role("button", name="Submit rerun…").count() == 0
            plan.focus()
            page.keyboard.press("Enter")
            submit.wait_for(timeout=5000)
            again = _calls(page, "plan_capsule_rerun")
            assert len(again) == 2
            assert again[1]["args"]["bindings"]["option-checkpoint"] == "/data/ckpt/net.zip-2.zip"
            assert "Submitted as job 4343" not in region.inner_text()
            assert len(_calls(page, "submit_run_plan")) == 1

            # A capsule that fails its check: the error, and neither it nor the one opened
            # before it stays on the page to be planned.
            refusal = (
                "The capsule does not pass its check: experiment.id is not the id of its "
                "content. Export it again with coperceive repro export --capsule instead of "
                "editing it."
            )
            page.evaluate(f"window.__importRefusal = {json.dumps(refusal)};")
            choose.focus()
            page.keyboard.press("Enter")
            region.get_by_role("alert").filter(has_text=refusal).wait_for(timeout=5000)
            assert region.get_by_role("button", name="Plan the rerun").count() == 0
            assert region.get_by_role("button", name="Submit rerun…").count() == 0
            assert "Capsule card-0123456789ab" not in region.inner_text()
            assert region.get_by_label(re.compile(r"Path on the cluster for")).count() == 0

            for theme in ("dark", "light"):
                page.evaluate(f"document.documentElement.dataset.theme = {json.dumps(theme)};")
                page.wait_for_timeout(100)
                violations = _axe_serious_violations(page)
                assert violations == [], f"axe serious/critical violations ({theme}): {violations}"
        finally:
            ctx.close()
            browser.close()


def test_run_history_reruns_the_same_plan_after_the_shared_dialog(desktop_server_url: str) -> None:
    """Re-run with same plan renders the saved plan with the time limit the job had (not a
    fixed four hours), shows it in the shared dialog with the focus on Cancel and says it
    writes into that run's folder; it submits once, only from the dialog."""
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        _require_or_skip(f"Playwright unavailable: {exc}")
        return

    with sync_playwright() as p:
        browser, ctx, page = _open_rerun_page(p, desktop_server_url)
        try:
            again = page.get_by_role("button", name="Re-run with same plan")
            again.wait_for(timeout=10000)
            again.focus()
            page.keyboard.press("Enter")
            dialog = page.get_by_role("alertdialog")
            dialog.wait_for(timeout=5000)
            assert _active(page) == "Cancel"
            (preview,) = _calls(page, "preview_submission")
            assert preview["args"]["options"]["walltime"] == "01:00:00"
            text = dialog.inner_text()
            assert page.evaluate("() => window.__sameScript").strip() in text
            assert "writes into the run folder of job 4242" in text
            written = dialog.get_by_label("Details", exact=True).get_by_label(
                "Job spec", exact=True
            )
            assert written.text_content() == page.evaluate("() => window.__jobSpecs[1]")
            assert "skips each scene that already has its boxes" in text
            assert "model run stops with exit 1" in text
            assert "the job ends failed" in text
            assert page.get_by_role("checkbox").count() == 0
            page.keyboard.press("Escape")
            dialog.wait_for(state="detached", timeout=5000)
            assert _calls(page, "submit_run_plan") == []
            assert _active(page) == "Re-run with same plan"

            page.keyboard.press("Enter")
            dialog.wait_for(timeout=5000)
            page.wait_for_function(CONFIRM_ANSWERED, timeout=5000)
            page.keyboard.press("Tab")
            assert _active(page) == "Submit job"
            page.keyboard.press("Enter")
            page.get_by_role("status").filter(has_text="Resubmitted as job 4344").wait_for(
                timeout=5000
            )
            (submitted,) = _calls(page, "submit_run_plan")
            assert submitted["args"]["options"]["walltime"] == "01:00:00"
            assert submitted["args"]["previewHash"] == "00000000000000bb"
            assert submitted["args"]["confirmed"] is True

            # A completed run already has every scene: its plan is not offered again, and the
            # page says why and what to do instead.
            chips = page.get_by_role("group", name="Filter runs by state")
            chips.get_by_role("button", name=re.compile(r"^Completed")).focus()
            page.keyboard.press("Enter")
            page.get_by_text("Job 4241 completed, so its run already has every scene").wait_for(
                timeout=5000
            )
            assert page.get_by_role("button", name="Re-run with same plan").count() == 0
            assert "plan it again in New evaluation" in page.inner_text("body")
            violations = _axe_serious_violations(page)
            assert violations == [], f"axe serious/critical violations: {violations}"
        finally:
            ctx.close()
            browser.close()


SWEEP_INIT_JS = r"""
(() => {
  const manifest = "/data/code/fake_model_plugin/model.yaml";
  const entry = {
    id: "builtin:fake", name: "fake", description: "", source: "builtin", spec: null,
    registration_path: null, plugin_manifest: manifest,
    builtin: { name: "fake", manifest, error: null, modules: [],
               models: { default: { gpu: false, options: [] } } },
  };
  const command = (submit) =>
    "coperceive robustness sweep " +
    "'{\"latency_frames\":[0,1],\"pose_noise_xy\":[0,1.5],\"seeds\":[0]}'" +
    " --manifest " + manifest + " --model default --scenes /data/scenes/prepared" +
    " --slurm --slurm-array --slurm-array-limit 1" + (submit ? " --submit" : "");
  const values = [["0", "0"], ["0", "1.5"], ["1", "0"], ["1", "1.5"]];
  const cells = values.map(([latency, noise], index) => ({
    index,
    run_id: "sweep-1790000000-000000000" + index,
    argv: ["--perturb=latency_frames=" + latency + ",pose_noise_xy=" + noise + ",seed=0"],
  }));
  // The JSON form of per-agent faults, which the results matrix does not lay out.
  const perAgent = values.map(([latency], index) => ({
    index,
    run_id: "sweep-1790000000-000000000" + index,
    argv: ['--perturb={"seed":0,"agents":{"car-2":{"latency_frames":' + latency + "}}}"],
  }));
  const plan = (jobId) => ({
    command: command(jobId !== null),
    out: "/data/results/sweeps/sweep-1790000000",
    limits: {
      lines: [
        "array job model-fake-sweep-1790000000: 4 cells, at most 1 running at once",
        "time limit per task: 00:20:00",
        "upper bound: 1.34 CPU hours (4 tasks x 00:20:00 x 1 CPU); a task that ends " +
          "earlier uses less",
      ],
      job_name: "model-fake-sweep-1790000000", tasks: 4, at_once: 1,
      time_limit: "00:20:00", bound: "1.34 CPU hours",
    },
    script: "#!/bin/bash\n#SBATCH --array=0-3%1\n",
    task_map: "coperceive-array-tasks 1\n",
    cells: window.__sweepPerAgent ? perAgent : cells,
    job_id: jobId,
    warnings: ["warning: the manifest does not say whether the model reads its frames"],
  });
  window.__sweepCommand = command;
  window.__sweepCalls = [];
  const base = window.__TAURI_INTERNALS__.invoke;
  window.__TAURI_INTERNALS__.invoke = async (cmd, args) => {
    window.__sweepCalls.push({ cmd, args });
    if (cmd === "list_pipeline_options") return [entry];
    if (cmd === "sweep_array_command") return command(args.submit);
    if (cmd === "sweep_array_write") return plan(null);
    if (cmd === "sweep_array_submit") return plan("4242");
    if (cmd === "sweep_scores") {
      if (window.__sweepHeld) await window.__sweepHeld;
      return window.__sweepScores ?? { scores: null, problem: null, job: null };
    }
    if (cmd === "sweep_score_command") {
      const scoring = command(false) + " --score-only";
      return { command: scoring, partition: "test-cpu", time_limit: "04:00:00" };
    }
    if (cmd === "sweep_score_submit") return "4250";
    if (cmd === "sweep_array_status" && window.__sweepHeld) throw new Error("no scheduler");
    if (cmd === "sweep_array_status" && window.__sweepDone) {
      const done = (index) => ({ index, state: "completed", reported: "COMPLETED" });
      return { job_id: "4242", tasks: [0, 1, 2, 3].map(done), unanswered: [] };
    }
    if (cmd === "sweep_array_status") {
      return {
        job_id: "4242",
        tasks: [
          { index: 0, state: "completed", reported: "COMPLETED" },
          { index: 1, state: "running", reported: "RUNNING" },
          { index: 2, state: "pending", reported: "PENDING" },
          { index: 3, state: "failed", reported: "OUT_OF_MEMORY" },
        ],
        unanswered: [],
      };
    }
    if (cmd === "open_sweep_cell") {
      const run = { run_id: args.runId, scenes: ["coop"], predictions_root: "/tmp/p",
                    url: "http://127.0.0.1:1/" };
      return { run, scored: window.__sweepScored !== false };
    }
    return base(cmd, args);
  };
})();
"""


def test_sweeps_write_and_submit_by_keyboard(desktop_server_url: str) -> None:
    """Sweeps: each command is confirmed first (focus on Cancel, Escape runs nothing), the
    write shows the limits, the script and one row per task with its fault and run, the
    submission shows the limits again and sends back the command on screen, a form edit keeps
    the submitted array, and the page names the command that shows each task's state. No
    serious axe finding."""
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        _require_or_skip(f"Playwright unavailable: {exc}")
        return

    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context(viewport={"width": 1280, "height": 840}, color_scheme="dark")
        ctx.add_init_script("window.__AUDIT_THEME__ = 'dark';")
        ctx.add_init_script(TAURI_INIT_JS)
        ctx.add_init_script(SWEEP_INIT_JS)
        page = ctx.new_page()

        def calls(name: str) -> list[dict[str, Any]]:
            found = page.evaluate("() => window.__sweepCalls")
            return [call for call in cast(list[dict[str, Any]], found) if call["cmd"] == name]

        def active() -> str:
            script = "() => document.activeElement?.textContent?.trim() ?? ''"
            return cast(str, page.evaluate(script))

        try:
            page.goto(f"{desktop_server_url}/#/connect", wait_until="networkidle")
            page.get_by_role("button", name=re.compile(r"^Sweeps\b")).first.click()
            page.get_by_role("button", name="Read the cluster's models").click()
            page.get_by_label("Plugin", exact=True).select_option(
                value="/data/code/fake_model_plugin/model.yaml"
            )
            page.get_by_label("Model", exact=True).select_option(value="default")
            page.get_by_label("Prepared scenes folder", exact=True).fill("/data/scenes/prepared")
            page.get_by_label("Pose noise (x, y) (m)", exact=True).fill("0, 1.5")
            page.get_by_label("Latency (frames)", exact=True).fill("0, 1")
            page.get_by_role("status").filter(has_text="4 cells").wait_for(timeout=5000)

            write = page.get_by_role("button", name="Write job array…")
            dialog = page.get_by_role("alertdialog")
            write.focus()
            page.keyboard.press("Enter")
            dialog.wait_for(timeout=5000)
            assert active() == "Cancel"
            shown = page.evaluate("() => window.__sweepCommand(false)")
            assert shown in dialog.inner_text()
            page.keyboard.press("Escape")
            dialog.wait_for(state="detached", timeout=5000)
            assert calls("sweep_array_write") == []

            page.keyboard.press("Enter")
            dialog.wait_for(timeout=5000)
            page.keyboard.press("Tab")
            assert active() == "Write job array"
            page.keyboard.press("Enter")
            section = page.get_by_role("region", name="Job array")
            section.wait_for(timeout=5000)
            (sent,) = calls("sweep_array_write")
            assert sent["args"]["command"] == shown
            assert sent["args"]["request"]["axes"] == {
                "latency_frames": ["0", "1"],
                "pose_noise_xy": ["0", "1.5"],
            }
            text = section.inner_text()
            assert "time limit per task: 00:20:00" in text
            assert "upper bound: 1.34 CPU hours" in text
            assert "warning: the manifest does not say whether the model reads its frames" in text
            tasks = page.get_by_role("table", name="Tasks")
            rows = tasks.get_by_role("row")
            assert rows.count() == 5
            last = rows.nth(4).inner_text()
            assert "--perturb=latency_frames=1,pose_noise_xy=1.5,seed=0" in last
            assert "sweep-1790000000-0000000003" in last

            submit = page.get_by_role("button", name="Submit job array…")
            submit.focus()
            page.keyboard.press("Enter")
            dialog.wait_for(timeout=5000)
            assert active() == "Cancel"
            details = dialog.inner_text()
            assert "at most 1 running at once" in details and "1.34 CPU hours" in details
            page.keyboard.press("Tab")
            assert active() == "Submit job array"
            page.keyboard.press("Enter")
            page.get_by_role("heading", name="Job array 4242").wait_for(timeout=5000)
            (submitted,) = calls("sweep_array_submit")
            expected = page.evaluate("() => window.__sweepCommand(true)")
            assert submitted["args"]["command"] == expected

            # Preparing the next sweep keeps the submitted array, its job id and the command
            # that shows its tasks' states on the server.
            page.get_by_label("Seeds", exact=True).fill("0, 1")
            page.get_by_role("status").filter(has_text="8 cells").wait_for(timeout=5000)
            assert page.get_by_role("heading", name="Job array 4242").is_visible()
            assert page.get_by_role("button", name="Submit job array…").count() == 0
            followed = page.get_by_role("region", name="Job array 4242")
            status = (
                "coperceive robustness status --out /data/results/sweeps/sweep-1790000000"
                " --run-id sweep-1790000000"
            )
            assert followed.locator("code").inner_text() == status
            tasks_followed = followed.get_by_role("table", name="Tasks")
            assert "sweep-1790000000-0000000003" in tasks_followed.inner_text()

            for theme in ("dark", "light"):
                page.evaluate(f"document.documentElement.dataset.theme = {json.dumps(theme)};")
                page.wait_for_timeout(100)
                violations = _axe_serious_violations(page)
                assert violations == [], f"axe serious/critical violations ({theme}): {violations}"
        finally:
            ctx.close()
            browser.close()


def test_sweeps_task_states_matrix_open_run_and_saved_by_keyboard(desktop_server_url: str) -> None:
    """Sweeps, results side: the written array's cells in a matrix by their fault values (rows
    the first varied field, columns the second), every task's state a word in its cell after a
    read-only refresh, only a completed cell opens its run (the note names the viewer's
    Failures section), and a submitted sweep is kept on this computer and shown again after a
    reload. No serious axe finding."""
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        _require_or_skip(f"Playwright unavailable: {exc}")
        return

    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context(viewport={"width": 1280, "height": 840}, color_scheme="dark")
        ctx.add_init_script("window.__AUDIT_THEME__ = 'dark';")
        ctx.add_init_script(TAURI_INIT_JS)
        ctx.add_init_script(SWEEP_INIT_JS)
        page = ctx.new_page()

        def calls(name: str) -> list[dict[str, Any]]:
            found = page.evaluate("() => window.__sweepCalls")
            return [call for call in cast(list[dict[str, Any]], found) if call["cmd"] == name]

        def confirm(button: str) -> None:
            page.get_by_role("button", name=button).focus()
            page.keyboard.press("Enter")
            page.get_by_role("alertdialog").wait_for(timeout=5000)
            page.keyboard.press("Tab")
            page.keyboard.press("Enter")

        try:
            page.goto(f"{desktop_server_url}/#/connect", wait_until="networkidle")
            page.get_by_role("button", name=re.compile(r"^Sweeps\b")).first.click()
            page.get_by_role("button", name="Read the cluster's models").click()
            page.get_by_label("Plugin", exact=True).select_option(
                value="/data/code/fake_model_plugin/model.yaml"
            )
            page.get_by_label("Model", exact=True).select_option(value="default")
            page.get_by_label("Prepared scenes folder", exact=True).fill("/data/scenes/prepared")
            page.get_by_label("Pose noise (x, y) (m)", exact=True).fill("0, 1.5")
            page.get_by_label("Latency (frames)", exact=True).fill("0, 1")
            page.get_by_role("status").filter(has_text="4 cells").wait_for(timeout=5000)

            confirm("Write job array…")
            page.get_by_role("region", name="Job array").wait_for(timeout=5000)
            matrix = page.get_by_role("table", name="Results matrix")
            caption = matrix.locator("caption").inner_text()
            assert caption == "Rows: Latency (frames). Columns: Pose noise (x, y) (m)."
            headers = matrix.get_by_role("columnheader").all_inner_texts()
            assert headers == ["Latency (frames)", "0", "1.5"]
            corner = matrix.get_by_role("row").nth(2).get_by_role("cell").nth(1).inner_text()
            assert "Task 3 · seed 0" in corner and "sweep-1790000000-0000000003" in corner
            assert matrix.inner_text().count("Not submitted") == 4
            assert matrix.get_by_role("button").count() == 0

            confirm("Submit job array…")
            page.get_by_role("heading", name="Job array 4242").wait_for(timeout=5000)
            followed = page.get_by_role("region", name="Job array 4242")
            matrix = followed.get_by_role("table", name="Results matrix")
            assert matrix.inner_text().count("Not asked yet") == 4
            name = "Open run sweep-1790000000-000000000{} in the viewer"
            assert followed.get_by_role("button", name=name.format(0)).is_disabled()

            refreshed = followed.get_by_role("status", name="Task states")
            assert refreshed.inner_text() == ""
            followed.get_by_role("button", name="Refresh task states").focus()
            page.keyboard.press("Enter")
            matrix.get_by_text("Failed (the scheduler says OUT_OF_MEMORY)").wait_for(timeout=5000)
            # The count line of `robustness status`, announced in a live region.
            counted = (
                "Task states read for job array 4242: pending 1, running 1, completed 1, failed 1."
            )
            assert refreshed.inner_text() == counted
            (asked,) = calls("sweep_array_status")
            assert (asked["args"]["jobId"], asked["args"]["tasks"]) == ("4242", 4)
            assert asked["args"]["jobName"] == "model-fake-sweep-1790000000"
            for word in ("Completed", "Running", "Pending"):
                assert word in matrix.inner_text(), word
            tasks = followed.get_by_role("table", name="Tasks")
            last = tasks.get_by_role("row").nth(4).inner_text()
            assert "Failed (the scheduler says OUT_OF_MEMORY)" in last
            for index in (1, 2, 3):
                assert followed.get_by_role("button", name=name.format(index)).is_disabled()
            opened = followed.get_by_role("button", name=name.format(0))
            opened.focus()
            page.keyboard.press("Enter")
            note = followed.get_by_role("status").filter(has_text="Failures section")
            note.wait_for(timeout=5000)
            assert note.inner_text() == (
                "Opened run sweep-1790000000-0000000000 in the viewer. Its failure groups are in "
                "the viewer's Failures section."
            )
            (cell,) = calls("open_sweep_cell")
            (submitted,) = calls("sweep_array_submit")
            assert cell["args"]["runId"] == "sweep-1790000000-0000000000"
            assert cell["args"]["request"] == submitted["args"]["request"]
            # A cell the array ran but nothing has scored yet: the page says what to run.
            page.evaluate("() => { window.__sweepScored = false; }")
            opened.focus()
            page.keyboard.press("Enter")
            unscored = followed.get_by_role("status").filter(has_text="not scored yet")
            unscored.wait_for(timeout=5000)
            text = unscored.inner_text()
            assert "without the Slurm flags on the cluster, then open the run again." in text
            assert len(calls("open_sweep_cell")) == 2

            script = "() => JSON.parse(localStorage.getItem('coperceive-sweep-arrays'))"
            stored = page.evaluate(script)
            assert [entry["plan"]["job_id"] for entry in stored] == ["4242"]
            page.reload(wait_until="networkidle")
            page.get_by_role("button", name=re.compile(r"^Sweeps\b")).first.click()
            kept = page.get_by_role("region", name="Submitted sweeps on this computer")
            label = re.compile(r"^Show sweep-\d+: job array 4242, 4 tasks on ")
            show = kept.get_by_role("button", name=label)
            show.focus()
            page.keyboard.press("Enter")
            page.get_by_role("heading", name="Job array 4242").wait_for(timeout=5000)
            again = page.get_by_role("region", name="Job array 4242").inner_text()
            assert "Kept on this computer since" in again
            assert kept.count() == 0

            for theme in ("dark", "light"):
                page.evaluate(f"document.documentElement.dataset.theme = {json.dumps(theme)};")
                page.wait_for_timeout(100)
                violations = _axe_serious_violations(page)
                assert violations == [], f"axe serious/critical violations ({theme}): {violations}"
        finally:
            ctx.close()
            browser.close()


def test_sweeps_score_a_finished_sweep_and_read_its_scores_by_keyboard(
    desktop_server_url: str,
) -> None:
    """Sweeps, from a finished sweep to its scores: after a refresh each cell says that it is
    not scored; Score the cells… shows the exact command with the focus on Cancel, Escape runs
    nothing, and the confirmed command is sent as shown, after which the focus is on Refresh
    task states; the buttons work again only when both questions of a refresh have ended,
    also when the first one failed; a later refresh shows each cell's
    number with its metric, the metric can be changed, and every digit can be shown. The page
    then says how the numbers were made. A chart of the same metric and its table follow both
    choices, over the fault field chosen for it. No serious axe finding."""
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        _require_or_skip(f"Playwright unavailable: {exc}")
        return

    config = {
        "eval": "default",
        "path": None,
        "max_range_m": None,
        "min_visibility": None,
        "classes_renamed": False,
        "criterion": "iou_bev",
        "protocol": "ranking per_frame, ground truth connected_union (70 m)",
        "class_thresholds": False,
    }
    scored = {
        "scores": {
            "metrics": [
                {**config, "field": "mAP@0.5 all", "threshold": 0.5, "headline": True},
                {**config, "field": "mAP@0.7 all", "threshold": 0.7, "headline": False},
            ],
            "preset": None,
            "cells": [[0.7123456789012345, 0.25], [0.7124, 0.125], [0.5, None], [0.375, 0.0]],
        },
        "problem": None,
        "job": None,
    }
    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context(viewport={"width": 1280, "height": 840}, color_scheme="dark")
        ctx.add_init_script("window.__AUDIT_THEME__ = 'dark';")
        ctx.add_init_script(TAURI_INIT_JS)
        ctx.add_init_script(SWEEP_INIT_JS)
        ctx.add_init_script("window.__sweepDone = true;")
        page = ctx.new_page()

        def calls(name: str) -> list[dict[str, Any]]:
            found = page.evaluate("() => window.__sweepCalls")
            return [call for call in cast(list[dict[str, Any]], found) if call["cmd"] == name]

        def press(button: str) -> None:
            page.get_by_role("button", name=button).focus()
            page.keyboard.press("Enter")

        def confirm(button: str) -> None:
            press(button)
            page.get_by_role("alertdialog").wait_for(timeout=5000)
            page.keyboard.press("Tab")
            page.keyboard.press("Enter")

        try:
            page.goto(f"{desktop_server_url}/#/connect", wait_until="networkidle")
            page.get_by_role("button", name=re.compile(r"^Sweeps\b")).first.click()
            page.get_by_role("button", name="Read the cluster's models").click()
            page.get_by_label("Plugin", exact=True).select_option(
                value="/data/code/fake_model_plugin/model.yaml"
            )
            page.get_by_label("Model", exact=True).select_option(value="default")
            page.get_by_label("Prepared scenes folder", exact=True).fill("/data/scenes/prepared")
            page.get_by_label("Pose noise (x, y) (m)", exact=True).fill("0, 1.5")
            page.get_by_label("Latency (frames)", exact=True).fill("0, 1")
            page.get_by_role("status").filter(has_text="4 cells").wait_for(timeout=5000)
            confirm("Write job array…")
            page.get_by_role("region", name="Job array").wait_for(timeout=5000)
            confirm("Submit job array…")
            page.get_by_role("heading", name="Job array 4242").wait_for(timeout=5000)
            followed = page.get_by_role("region", name="Job array 4242")
            matrix = followed.get_by_role("table", name="Results matrix")
            scores = followed.get_by_role("status", name="Scores")
            assert scores.inner_text() == ""
            assert followed.get_by_role("button", name="Score the cells…").count() == 0

            press("Refresh task states")
            scores.get_by_text("The sweep has no scores on the server.").wait_for(timeout=5000)
            assert matrix.inner_text().count("Not scored yet") == 4
            (asked,) = calls("sweep_scores")
            assert re.fullmatch(r"sweep-\d+", asked["args"]["runId"])
            assert asked["args"]["cells"] == [f"sweep-1790000000-000000000{i}" for i in range(4)]

            press("Score the cells…")
            dialog = page.get_by_role("alertdialog")
            dialog.wait_for(timeout=5000)
            assert dialog.get_by_role("button", name="Cancel").evaluate(
                "(button) => button === document.activeElement"
            )
            text = dialog.inner_text()
            assert "Score the cells of this sweep?" in text and "no GPU" in text
            shown = page.evaluate("() => window.__sweepCommand(false) + ' --score-only'")
            assert shown in text
            page.keyboard.press("Escape")
            dialog.wait_for(state="detached", timeout=5000)
            assert calls("sweep_score_submit") == []

            confirm("Score the cells…")
            pending = "Scoring job 4250 is pending. Refresh again when it has ended."
            scores.get_by_text(pending).wait_for(timeout=5000)
            (sent,) = calls("sweep_score_submit")
            (submitted,) = calls("sweep_array_submit")
            assert sent["args"]["command"] == shown
            assert sent["args"]["request"] == submitted["args"]["request"]
            assert followed.get_by_role("button", name="Score the cells…").count() == 0
            # The button that opened the dialog is gone: the focus is on the next step.
            page.wait_for_function(
                "() => document.activeElement?.textContent === 'Refresh task states'", timeout=5000
            )

            # The scheduler's answer fails while the scores are still being read.
            page.evaluate(
                "() => { window.__sweepHeld = new Promise((done) => {"
                " window.__sweepRelease = done; }); }"
            )
            page.keyboard.press("Enter")
            page.wait_for_function(
                "() => window.__sweepCalls.filter((c) => c.cmd === 'sweep_scores').length === 2",
                timeout=5000,
            )
            assert followed.get_by_role("button", name="Asking the scheduler…").is_disabled()
            assert followed.get_by_role("alert").count() == 0
            page.evaluate("() => { window.__sweepRelease(); window.__sweepHeld = null; }")
            followed.get_by_role("alert").filter(has_text="no scheduler").wait_for(timeout=5000)
            assert followed.get_by_role("button", name="Refresh task states").is_enabled()

            page.evaluate(f"() => {{ window.__sweepScores = {json.dumps(scored)}; }}")
            press("Refresh task states")
            scores.get_by_text("Scores read for 4 cells: 2 metrics.").wait_for(timeout=5000)
            # Two numbers that are equal to three decimals never read the same.
            for number in ("0.7123", "0.7124", "0.5000", "0.3750"):
                assert f"mAP@0.5 {number}" in matrix.inner_text(), number
            note = "Protocol: ranking per_frame, ground truth connected_union (70 m)."
            assert note in followed.inner_text()

            # The same numbers as lines over the first fault field, in words and in a table.
            chart = followed.get_by_role("region", name="Chart of the scores")
            line = "default, Pose noise (x, y) (m)"
            words = (
                f"mAP@0.5 against Latency (frames), 2 lines. {line} 0: 0.7123 at 0, 0.5000 at 1. "
                f"{line} 1.5: 0.7124 at 0, 0.3750 at 1."
            )
            chart.get_by_role("img", name=words, exact=True).wait_for(timeout=5000)
            assert "The vertical axis does not start at 0." in chart.inner_text()
            numbers = chart.get_by_role("table", name="Numbers of the chart")

            def row(at: int) -> list[str]:
                cells = numbers.locator("tbody tr").nth(at).locator("th, td")
                return cells.all_inner_texts()

            assert row(1) == ["1", "0.5000", "0.3750"]
            field = chart.get_by_label("Fault field on the horizontal axis")
            field.focus()
            field.select_option(label="Pose noise (x, y) (m)")
            title = chart.get_by_text("mAP@0.5 against Pose noise (x, y) (m)", exact=True)
            title.wait_for(timeout=5000)
            assert row(1) == ["1.5", "0.7124", "0.3750"]
            page.keyboard.press("Tab")
            focused = page.evaluate("() => document.activeElement?.getAttribute('aria-label')")
            assert focused == "Table of the chart"

            page.get_by_label("Show every digit").focus()
            page.keyboard.press("Space")
            matrix.get_by_text("mAP@0.5 0.7123456789012345").wait_for(timeout=5000)
            assert row(0) == ["0", "0.7123456789012345", "0.5"]
            # The arrow keys open the list on some systems, so the choice is made by its name.
            page.get_by_label("Metric in the cells").select_option(label="mAP@0.7")
            matrix.get_by_text("No mAP@0.7: no class has ground truth").wait_for(timeout=5000)
            assert "mAP@0.7 0.125" in matrix.inner_text()
            assert row(0) == ["0", "0.25", "No number"]
            missing = "No point for default, Latency (frames) 1 at 0: its cell has no number."
            assert missing in chart.inner_text()
            name = "Open run sweep-1790000000-0000000003 in the viewer"
            assert followed.get_by_role("button", name=name).is_enabled()

            for theme in ("dark", "light"):
                page.evaluate(f"document.documentElement.dataset.theme = {json.dumps(theme)};")
                # Until no colour is on its way to the other theme's.
                page.wait_for_function(
                    "() => !document.getAnimations().some((a) => a instanceof CSSTransition)",
                    timeout=5000,
                )
                violations = _axe_serious_violations(page)
                assert violations == [], f"axe serious/critical violations ({theme}): {violations}"
        finally:
            ctx.close()
            browser.close()


def test_sweeps_per_agent_cells_open_from_the_task_table(desktop_server_url: str) -> None:
    """Sweeps, a fault text the results matrix does not lay out (the JSON form of per-agent
    faults): no matrix, the page says so, and each task's row has Open run, enabled only for
    a completed task. No serious axe finding."""
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        _require_or_skip(f"Playwright unavailable: {exc}")
        return

    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context(viewport={"width": 1280, "height": 840}, color_scheme="dark")
        ctx.add_init_script("window.__AUDIT_THEME__ = 'dark';")
        ctx.add_init_script(TAURI_INIT_JS)
        ctx.add_init_script(SWEEP_INIT_JS)
        ctx.add_init_script("window.__sweepPerAgent = true;")
        page = ctx.new_page()

        def confirm(button: str) -> None:
            page.get_by_role("button", name=button).focus()
            page.keyboard.press("Enter")
            page.get_by_role("alertdialog").wait_for(timeout=5000)
            page.keyboard.press("Tab")
            page.keyboard.press("Enter")

        try:
            page.goto(f"{desktop_server_url}/#/connect", wait_until="networkidle")
            page.get_by_role("button", name=re.compile(r"^Sweeps\b")).first.click()
            page.get_by_role("button", name="Read the cluster's models").click()
            page.get_by_label("Plugin", exact=True).select_option(
                value="/data/code/fake_model_plugin/model.yaml"
            )
            page.get_by_label("Model", exact=True).select_option(value="default")
            page.get_by_label("Prepared scenes folder", exact=True).fill("/data/scenes/prepared")
            page.get_by_label("Pose noise (x, y) (m)", exact=True).fill("0, 1.5")
            page.get_by_label("Latency (frames)", exact=True).fill("0, 1")
            page.get_by_role("status").filter(has_text="4 cells").wait_for(timeout=5000)
            confirm("Write job array…")
            page.get_by_role("region", name="Job array").wait_for(timeout=5000)
            confirm("Submit job array…")
            page.get_by_role("heading", name="Job array 4242").wait_for(timeout=5000)
            followed = page.get_by_role("region", name="Job array 4242")
            assert followed.get_by_role("table", name="Results matrix").count() == 0
            said = "the task table below lists each one, with Open run on a completed one."
            assert said in followed.inner_text()

            followed.get_by_role("button", name="Refresh task states").focus()
            page.keyboard.press("Enter")
            tasks = followed.get_by_role("table", name="Tasks")
            tasks.get_by_text("Failed (the scheduler says OUT_OF_MEMORY)").wait_for(timeout=5000)
            name = "Open run sweep-1790000000-000000000{} in the viewer"
            for index in (1, 2, 3):
                button = tasks.get_by_role("button", name=name.format(index))
                assert button.is_disabled(), index
            first = tasks.get_by_role("row").nth(1)
            first.get_by_role("button", name=name.format(0)).focus()
            page.keyboard.press("Enter")
            note = followed.get_by_role("status").filter(has_text="Failures section")
            note.wait_for(timeout=5000)
            found = cast(list[dict[str, Any]], page.evaluate("() => window.__sweepCalls"))
            runs = [call["args"]["runId"] for call in found if call["cmd"] == "open_sweep_cell"]
            assert runs == ["sweep-1790000000-0000000000"]

            for theme in ("dark", "light"):
                page.evaluate(f"document.documentElement.dataset.theme = {json.dumps(theme)};")
                page.wait_for_timeout(100)
                violations = _axe_serious_violations(page)
                assert violations == [], f"axe serious/critical violations ({theme}): {violations}"
        finally:
            ctx.close()
            browser.close()


# The same page with a plugin of three models; a sweep over two of them is a grid.
GRID_INIT_JS = r"""
(() => {
  const manifest = "/data/code/fake_model_plugin/grid-model.yaml";
  const model = (title, dataset, fusion) => ({
    gpu: true, options: ["checkpoint"],
    zoo: { title, dataset, fusion, method: fusion, modalities: ["lidar"] },
  });
  const entry = {
    id: "builtin:fake", name: "fake", description: "", source: "builtin", spec: null,
    registration_path: null, plugin_manifest: manifest,
    builtin: { name: "fake", manifest, error: null, modules: [], models: {
      late: model("Late fusion", "opv2v", "late"),
      early: model("Early fusion", "opv2v", "early"),
      other: model("Another dataset", "griffin", "late"),
    } },
  };
  const out = "/data/results/sweeps/grid-1790000000";
  const sha = "ab".repeat(32);
  const command = (submit, hash) =>
    'coperceive experiment grid \'{"format":"coperceive-experiment-grid"}\' --bind out=' + out +
    (submit ? " --submit --yes --files-sha256 " + hash : "");
  const cells = ["late", "early"].flatMap((key, row) => ["0", "0.5"].map((noise, column) => ({
    index: row * 2 + column,
    run_id: "grid-1790000000-00000000000" + (row * 2 + column),
    argv: ["--model=" + key, "--perturb=pose_noise_xy=" + noise + ",seed=0"],
  })));
  const plan = (jobId, hash) => ({
    command: command(jobId !== null, hash), out,
    limits: {
      lines: [
        "array job model-fake-grid-1790000000: 4 cells, at most 1 running at once",
        "time limit per task: 00:20:00",
        "upper bound: 1.34 GPU hours (4 tasks x 00:20:00 x 1 GPU); a task that ends " +
          "earlier uses less",
      ],
      job_name: "model-fake-grid-1790000000", tasks: 4, at_once: 1,
      time_limit: "00:20:00", bound: "1.34 GPU hours",
    },
    script: "#!/bin/bash\n#SBATCH --array=0-3%1\n", task_map: "coperceive-array-tasks 2\n",
    cells, job_id: jobId, warnings: [], files_sha256: sha,
  });
  window.__gridScores = null;
  window.__rerunCalls = [];
  const base = window.__TAURI_INTERNALS__.invoke;
  window.__TAURI_INTERNALS__.invoke = async (cmd, args) => {
    window.__rerunCalls.push({ cmd, args });
    if (cmd === "list_pipeline_options") return [entry];
    if (cmd === "sweep_array_command") return command(args.submit, args.request.files_sha256);
    if (cmd === "sweep_array_write") return plan(null);
    if (cmd === "sweep_array_submit") return plan("4242", args.request.files_sha256);
    if (cmd === "sweep_scores") return { scores: window.__gridScores, problem: null, job: null };
    if (cmd === "sweep_score_command") {
      const collect = "coperceive experiment grid-scores --out " + out;
      return { command: collect, partition: "", time_limit: "" };
    }
    if (cmd === "sweep_score_submit") {
      window.__gridScores = window.__gridScoresNext;
      return "";
    }
    if (cmd === "sweep_array_status") {
      const states = ["completed", "running", "completed", "pending"];
      const tasks = states.map((state, index) => ({ index, state, reported: state }));
      return { job_id: "4242", tasks, unanswered: [] };
    }
    return base(cmd, args);
  };
})();
"""


def test_sweeps_compare_models_by_keyboard(desktop_server_url: str) -> None:
    """Sweeps over models: a model can be ticked only once its checkpoint is named, and says
    so; two models by two values are written, then submitted with the hash of the files shown
    and every cell in the dialog, whose focus is on Cancel both times; the matrix has the
    model as its rows; the scores of the finished cells are collected by a confirmed command
    that submits no job, and a cell without one says why. No serious axe finding."""
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        _require_or_skip(f"Playwright unavailable: {exc}")
        return

    metric = {
        "eval": "default",
        "path": None,
        "field": "mAP@0.5 all",
        "threshold": 0.5,
        "headline": True,
        "max_range_m": None,
        "min_visibility": None,
        "classes_renamed": False,
        "criterion": "iou_bev",
        "protocol": "ranking per_frame, ground truth connected_union (70 m)",
        "class_thresholds": False,
    }
    reason = "it has no run yet"
    scored = {
        "metrics": [metric],
        "preset": None,
        "cells": [[0.75], [None], [0.5], [None]],
        "unscored": [None, reason, None, reason],
    }
    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context(viewport={"width": 1280, "height": 840}, color_scheme="dark")
        ctx.add_init_script("window.__AUDIT_THEME__ = 'dark';")
        ctx.add_init_script(TAURI_INIT_JS)
        ctx.add_init_script(GRID_INIT_JS)
        ctx.add_init_script(f"window.__gridScoresNext = {json.dumps(scored)};")
        page = ctx.new_page()
        dialog = page.get_by_role("alertdialog")

        def opened(button: str) -> str:
            """The dialog the button opens by keyboard, with the focus on Cancel."""
            page.get_by_role("button", name=button).focus()
            page.keyboard.press("Enter")
            dialog.wait_for(timeout=5000)
            assert _active(page) == "Cancel"
            return dialog.inner_text()

        def confirm(button: str) -> None:
            page.keyboard.press("Tab")
            assert _active(page) == button
            page.keyboard.press("Enter")

        try:
            page.goto(f"{desktop_server_url}/#/connect", wait_until="networkidle")
            page.get_by_role("button", name=re.compile(r"^Sweeps\b")).first.click()
            page.get_by_role("button", name="Read the cluster's models").click()
            page.get_by_label("Plugin", exact=True).select_option(
                value="/data/code/fake_model_plugin/grid-model.yaml"
            )
            page.get_by_role("checkbox", name="Compare several models").focus()
            page.keyboard.press("Space")
            models = page.get_by_role("group", name="Models to compare")
            models.wait_for(timeout=5000)
            assert page.get_by_label("Model", exact=True).count() == 0
            models.get_by_label("Trained on").select_option(label="opv2v")
            assert models.get_by_role("checkbox").count() == 2
            late = models.get_by_role("checkbox", name="Late fusion (late)")
            assert late.is_disabled()
            assert models.inner_text().count("Name its checkpoint file to choose it.") == 2
            for key, title in (("late", "Late fusion (late)"), ("early", "Early fusion (early)")):
                file = models.get_by_label(f"Checkpoint of {key}", exact=True)
                file.fill(f"/data/code/ckpt/{key}.zip")
                box = models.get_by_role("checkbox", name=title)
                box.focus()
                page.keyboard.press("Space")
                assert box.is_checked()
            page.get_by_label("Prepared scenes folder", exact=True).fill("/data/scenes/prepared")
            page.get_by_role("status").filter(has_text="2 cells, run id grid-").wait_for(
                timeout=5000
            )
            page.get_by_label("Pose noise (x, y) (m)", exact=True).fill("0, 0.5")
            page.get_by_role("status").filter(has_text="4 cells, run id grid-").wait_for(
                timeout=5000
            )

            shown = "--bind out=/data/results/sweeps/grid-1790000000"
            assert shown in opened("Write job array…")
            page.keyboard.press("Escape")
            dialog.wait_for(state="detached", timeout=5000)
            assert _calls(page, "sweep_array_write") == []
            opened("Write job array…")
            confirm("Write job array")
            page.get_by_role("region", name="Job array").wait_for(timeout=5000)
            (sent,) = _calls(page, "sweep_array_write")
            request = sent["args"]["request"]
            assert re.fullmatch(r"grid-\d+", request["run_id"])
            assert (request["plugin"], request["model"]) == ("fake", "late")
            assert request["models"] == [
                {"key": key, "checkpoint": f"/data/code/ckpt/{key}.zip"}
                for key in ("late", "early")
            ]

            details = opened("Submit job array…")
            assert "1.34 GPU hours" in details
            assert f"--submit --yes --files-sha256 {'ab' * 32}" in details
            for index, argv in enumerate(("late", "late", "early", "early")):
                assert f"--model={argv}" in details
                assert f"grid-1790000000-00000000000{index}" in details
            confirm("Submit job array")
            page.get_by_role("heading", name="Job array 4242").wait_for(timeout=5000)
            (submitted,) = _calls(page, "sweep_array_submit")
            assert submitted["args"]["request"] == {**request, "files_sha256": "ab" * 32}
            followed = page.get_by_role("region", name="Job array 4242")
            assert followed.locator("code").inner_text() == (
                "coperceive experiment grid-status --out /data/results/sweeps/grid-1790000000"
                " --run-id grid-1790000000"
            )
            matrix = followed.get_by_role("table", name="Results matrix")
            caption = "Rows: Model. Columns: Pose noise (x, y) (m)."
            assert matrix.locator("caption").inner_text() == caption
            assert matrix.get_by_role("rowheader").all_inner_texts() == ["late", "early"]

            followed.get_by_role("button", name="Refresh task states").focus()
            page.keyboard.press("Enter")
            scores = followed.get_by_role("status", name="Scores")
            scores.get_by_text("the scores are not collected yet").wait_for(timeout=5000)
            text = opened("Collect the scores…")
            assert "coperceive experiment grid-scores --out" in text and "submits no job" in text
            confirm("Collect scores")
            scores.get_by_text("Scores read for 2 of 4 cells: 1 metric.").wait_for(timeout=5000)
            assert "mAP@0.5 0.750" in matrix.inner_text()
            assert matrix.inner_text().count(f"No score when they were collected: {reason}") == 2
            # A line per model; a cell without a score is a gap, named by its model and value.
            chart = followed.get_by_role("region", name="Chart of the scores")
            words = (
                "mAP@0.5 against Pose noise (x, y) (m), 2 lines. "
                "late: 0.750 at 0, no number at 0.5. early: 0.500 at 0, no number at 0.5."
            )
            assert chart.get_by_role("img", name=words, exact=True).count() == 1
            assert "No point for early at 0.5: its cell has no number." in chart.inner_text()
            # The other two cells have not finished, so there is nothing more to collect.
            assert followed.get_by_role("button", name="Collect the scores…").count() == 0
            _no_axe_violations(page)
        finally:
            ctx.close()
            browser.close()


# A server that writes and submits a training; `window.__trainingServer` says how its job and
# its run folder stand ("queued", "running", "lost", "stopped" before its run folder, "failed",
# "trained"), and `window.__trainingSteps` how many steps its curve has.
TRAINING_INIT_JS = r"""
(() => {
  const manifest = "/plugins/faketrain/model.yaml";
  const entry = {
    id: "builtin:faketrain", name: "faketrain", description: "", source: "builtin",
    spec: { name: "faketrain", script: manifest, interpreter: ["coperceive"], arguments: [],
            environment: { kind: "none", modules: [], interpreter: null, container_image: null,
                           coperceive_command: ["coperceive"], wheelhouse: null,
                           compute_has_internet: false },
            output_contract: "coperceive-pipeline-1", description: "" },
    registration_path: null, plugin_manifest: manifest,
    builtin: { name: "faketrain", manifest, error: null, modules: [],
               models: { default: { gpu: true, options: ["mode", "checkpoint"],
                                    raw_inputs: false } } },
  };
  const out = "/scratch/coperceive/results/training";
  const script = (run) => "#!/bin/bash\n#SBATCH --job-name=train-faketrain-" + run +
    "\n#SBATCH --error=/scratch/coperceive/logs/%x-%j.err\ntrue\n";
  const command = ({ request, scriptSha256 }) =>
    "coperceive experiment train '" + request.experiment + "' --run-id=" + request.run_id +
    (request.resume_from ? " --bind=resume_from=" + request.resume_from : "") +
    (scriptSha256 ? " --submit --yes --script-sha256=" + scriptSha256 : "");
  const checkpoint = (epoch, validation) => ({
    epoch, name: "ckpt-" + epoch + ".bin", size_bytes: 3145728,
    modified_utc: "2026-01-02T03:0" + epoch + ":00Z", validation,
  });
  const archive = "/scratch/coperceive/results/training-packages/";
  const packaging = ({ request, checkpoint }) =>
    "coperceive model package --run-id=" + request.run_id + " --checkpoint=" + checkpoint.name;
  window.__trainingSteps = 4;
  window.__trainingServer = "queued";
  window.__trainingCommand = command;
  window.__rerunCalls = [];
  const base = window.__TAURI_INTERNALS__.invoke;
  window.__TAURI_INTERNALS__.invoke = async (cmd, args) => {
    const server = window.__trainingServer;
    window.__rerunCalls.push({ cmd, args });
    if (cmd === "list_pipeline_options") return [entry];
    if (cmd === "list_eval_presets") return { presets: [], unavailable: null };
    if (cmd === "training_command") {
      if (args.request.time_limit === "2 hours") {
        throw 'The time limit "2 hours" is not one a job takes. Give it as HH:MM:SS.';
      }
      return command(args);
    }
    if (cmd === "training_write") {
      return { out, job_name: "train-faketrain-" + args.request.run_id,
               script: script(args.request.run_id), script_sha256: "a".repeat(64),
               lines: ["experiment exp-0123456789ab", "--time from the command line"] };
    }
    if (cmd === "training_submit") return "4242";
    if (cmd === "training_resume_request") {
      const experiment = JSON.parse(args.request.experiment);
      experiment.train = { ...experiment.train, epochs: args.epochs, resume: true };
      return { ...args.request, run_id: args.runId, experiment: JSON.stringify(experiment),
               resume_from: out + "/" + args.request.run_id + "/" + args.checkpoint.name };
    }
    if (cmd === "training_status") {
      if (server === "lost") throw "Could not read the job's state: ssh timed out. Try again.";
      const live = server === "queued" || server === "running";
      const bad = server === "failed" || server === "stopped";
      return { job_id: "4242", plan_id: args.runId, job_name: args.jobName,
               state: server === "running" ? server
                 : live ? "pending" : bad ? "failed" : "completed",
               queue_reason: live ? "Priority" : null, elapsed: live ? null : "00:10:00",
               time_left: null, node: null, exit_code: bad ? 3 : null };
    }
    if (cmd === "training_checkpoints") {
      if (server === "queued" || server === "stopped") return null;
      if (server === "lost") throw "Could not read the checkpoints: ssh timed out.";
      const checkpoints =
        server === "failed" ? [] : [checkpoint(1, 0.5), checkpoint(2, 0.9), checkpoint(3, null)];
      return { metric: "score", better: "higher", checkpoints,
               best: checkpoints.length ? "ckpt-2.bin" : null,
               reason: "validation score 0.9 at epoch 2, higher is better" };
    }
    if (cmd === "training_curve") {
      const steps = server === "failed" ? 0 : window.__trainingSteps;
      const train = Array.from({ length: steps }, (_, at) => ({
        position: (at + 1) / 4, epoch: Math.floor(at / 4) + 1, iteration: (at % 4) + 1,
        values: { loss: 2 / (at + 1) },
      }));
      const validation = steps ? [{ epoch: 1, value: 0.5 }, { epoch: 2, value: 0.9 }] : [];
      return { curve_file: steps > 0, value: steps ? "loss" : null, metric: "score",
               better: "higher", has_validation: true, train_points: steps,
               validation_points: validation.length,
               train, validation, best_epoch: steps ? 2 : null, train_not_finite: 0,
               validation_not_finite: 0, names_left_out: 0, skipped: 0, truncated: false };
    }
    if (cmd === "training_package_command") return packaging(args);
    if (cmd === "training_package_checkpoint") {
      if (window.__packageFails) throw "The cluster's coperceive did not package it: disk full.";
      const stem = args.checkpoint.name.replace(".bin", "");
      return { archive: archive + args.request.run_id + "-" + stem + ".zip", reused: false };
    }
    return base(cmd, args);
  };
})();
"""


def _open_training_page(p: Any, url: str, clock: bool = False) -> tuple[Any, Any, Any]:
    browser = p.chromium.launch()
    ctx = browser.new_context(viewport={"width": 1280, "height": 900}, color_scheme="dark")
    ctx.add_init_script("window.__AUDIT_THEME__ = 'dark';")
    ctx.add_init_script(TAURI_INIT_JS)
    ctx.add_init_script(TRAINING_INIT_JS)
    page = ctx.new_page()
    if clock:
        page.clock.install()
    page.goto(f"{url}/#/connect", wait_until="networkidle")
    page.get_by_role("button", name=re.compile(r"^Training\b")).first.click()
    page.get_by_role("button", name="Read the cluster's models").click()
    return browser, ctx, page


def _start_training(page: Any) -> str:
    """Fill the form, write the job script and submit it, all by keyboard; the run id."""
    page.get_by_label("Plugin", exact=True).select_option(value="faketrain")
    page.get_by_label("Model", exact=True).select_option(value="default")
    page.get_by_label("Epochs (optional)", exact=True).fill("2")
    page.get_by_label("Config changes (optional)", exact=True).fill("schedule.rate=2.0")
    page.get_by_label("Training config", exact=True).fill("/scratch/coperceive/data/train.cfg")
    page.get_by_label("Training data folder", exact=True).fill("/scratch/coperceive/data/train")
    page.get_by_label("Plugin options (optional)", exact=True).fill("mode=x y")
    page.get_by_label("Time limit", exact=True).fill("02:00:00")
    for button in ("Write job script…", "Submit training…"):
        page.get_by_role("button", name=button).focus()
        page.keyboard.press("Enter")
        page.get_by_role("alertdialog").wait_for(timeout=5000)
        assert _active(page) == "Cancel"
        page.keyboard.press("Tab")
        page.keyboard.press("Enter")
        page.get_by_role("alertdialog").wait_for(state="detached", timeout=5000)
    (sent,) = _calls(page, "training_submit")
    return cast(str, sent["args"]["request"]["run_id"])


def _no_axe_violations(page: Any) -> None:
    for theme in ("dark", "light"):
        page.evaluate(f"document.documentElement.dataset.theme = {json.dumps(theme)};")
        page.wait_for_timeout(100)
        violations = _axe_serious_violations(page)
        assert violations == [], f"axe serious/critical violations ({theme}): {violations}"


def test_training_starts_by_keyboard_after_two_confirmed_commands(desktop_server_url: str) -> None:
    """Training: a refused field is said and nothing runs, each command is confirmed first
    (focus on Cancel, Escape runs nothing), the script is on the page before Submit and in the
    second dialog, and the submission names the sha256 of that script. An experiment file
    takes the place of the form's choices. No serious axe finding."""
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        _require_or_skip(f"Playwright unavailable: {exc}")
        return

    with sync_playwright() as p:
        browser, ctx, page = _open_training_page(p, desktop_server_url)
        try:
            write = page.get_by_role("button", name="Write job script…")
            state = page.get_by_role("status", name="New training")
            assert write.is_disabled()
            assert "Choose a plugin from the cluster's list." in state.inner_text()
            page.get_by_label("Plugin", exact=True).select_option(value="faketrain")
            page.get_by_label("Model", exact=True).select_option(value="default")
            page.get_by_label("Config changes (optional)", exact=True).fill("schedule.rate=fast")
            assert 'The config change "schedule.rate=fast" is not' in state.inner_text()
            page.get_by_label("Config changes (optional)", exact=True).fill("schedule.rate=2.0")
            page.get_by_label("Time limit", exact=True).fill("2 hours")
            write.focus()
            page.keyboard.press("Enter")
            refused = page.get_by_role("alert").filter(has_text='The time limit "2 hours"')
            refused.wait_for(timeout=5000)
            dialog = page.get_by_role("alertdialog")
            assert dialog.count() == 0 and _calls(page, "training_write") == []

            page.get_by_label("Time limit", exact=True).fill("02:00:00")
            write.focus()
            page.keyboard.press("Enter")
            dialog.wait_for(timeout=5000)
            assert refused.count() == 0 and _active(page) == "Cancel"
            page.keyboard.press("Escape")
            dialog.wait_for(state="detached", timeout=5000)
            assert _calls(page, "training_write") == []
            page.keyboard.press("Enter")
            dialog.wait_for(timeout=5000)
            asked = _calls(page, "training_command")[-1]["args"]
            typed = '"overrides":[{"path":["schedule","rate"],"value":2.0}]'
            assert typed in asked["request"]["experiment"]
            shown = page.evaluate("(args) => window.__trainingCommand(args)", asked)
            assert shown in dialog.inner_text() and "submits nothing" in dialog.inner_text()
            page.keyboard.press("Tab")
            page.keyboard.press("Enter")
            script = page.get_by_role("region", name="Job script", exact=True)
            script.wait_for(timeout=5000)
            assert "#SBATCH --job-name=train-faketrain-train-" in script.inner_text()
            assert "nothing is submitted" in state.inner_text()
            (written,) = _calls(page, "training_write")
            assert written["args"]["command"] == shown
            assert _calls(page, "training_submit") == []
            _no_axe_violations(page)

            page.get_by_role("button", name="Submit training…").focus()
            page.keyboard.press("Enter")
            dialog.wait_for(timeout=5000)
            assert _active(page) == "Cancel"
            assert "#SBATCH --job-name=" in dialog.inner_text()
            assert "--submit --yes --script-sha256=" + "a" * 64 in dialog.inner_text()
            page.keyboard.press("Tab")
            page.keyboard.press("Enter")
            run_id = written["args"]["request"]["run_id"]
            # Exact: the written script's heading starts with the same words.
            submitted = page.get_by_role("heading", name=f"Training {run_id}", exact=True)
            submitted.wait_for(timeout=5000)
            assert f"Training {run_id} was submitted as job 4242." in state.inner_text()
            (sent,) = _calls(page, "training_submit")
            assert sent["args"]["scriptSha256"] == "a" * 64
            assert sent["args"]["request"] == written["args"]["request"]
            assert page.get_by_role("button", name="Submit training…").count() == 0

            # An experiment file: its own text is sent, and the form's choices are gone.
            text = json.dumps(
                {
                    "model": {"plugin": "faketrain", "key": "default"},
                    "config": {"overrides": []},
                    "train": {"epochs": 5, "seed": None, "resume": False},
                }
            )
            page.get_by_label("Experiment file (optional)", exact=True).set_input_files(
                {"name": "mine.json", "mimeType": "application/json", "buffer": text.encode()}
            )
            chosen = page.get_by_role("group", name="Chosen experiment")
            chosen.wait_for(timeout=5000)
            assert "mine.json: faketrain default, epochs 5, seed none" in chosen.inner_text()
            assert page.get_by_label("Model", exact=True).count() == 0
            write.focus()
            page.keyboard.press("Enter")
            dialog.wait_for(timeout=5000)
            request = _calls(page, "training_command")[-1]["args"]["request"]
            assert request["experiment"] == text and request["run_id"] != run_id
        finally:
            ctx.close()
            browser.close()


def test_training_curve_by_keyboard(desktop_server_url: str) -> None:
    """Training, while the job runs: the curve is read once a minute while the page is in front
    and only the job's state behind another page, and both charts have a text and the same
    numbers in tables, which open by keyboard.
    The page's clock is moved by the test. No serious axe finding."""
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        _require_or_skip(f"Playwright unavailable: {exc}")
        return

    with sync_playwright() as p:
        browser, ctx, page = _open_training_page(p, desktop_server_url, clock=True)
        try:
            run_id = _start_training(page)
            followed = page.get_by_role("region", name=f"Training {run_id}", exact=True)

            def minute(reads: int) -> None:
                """One minute passes; the job's state is then read for the ``reads``th time."""
                page.clock.run_for(60_000)
                page.wait_for_function(
                    "(reads) => window.__rerunCalls.filter("
                    "(call) => call.cmd === 'training_status').length >= reads",
                    arg=reads,
                    timeout=5000,
                )

            page.evaluate("() => { window.__trainingServer = 'running'; }")
            minute(1)
            charts = followed.get_by_role("group", name=f"Curve of {run_id}")
            charts.wait_for(timeout=5000)
            train = charts.get_by_role("img", name=re.compile("^Training loss against the epoch"))
            assert "4 steps shown: first 2, last 0.5" in (train.get_attribute("aria-label") or "")
            scores = charts.get_by_role("img", name=re.compile("^Validation score against"))
            assert "Best (higher is better): epoch 2" in (scores.get_attribute("aria-label") or "")
            assert "Training loss per step (solid line)" in charts.inner_text()

            page.get_by_role("button", name=re.compile(r"^Sweeps\b")).first.click()
            followed.wait_for(state="hidden", timeout=5000)
            minute(2)
            minute(3)  # the read before this one has ended, and it asked for the state alone
            assert len(_calls(page, "training_curve")) == 1
            page.get_by_role("button", name=re.compile(r"^Training\b")).first.click()
            followed.wait_for(timeout=5000)
            page.evaluate("() => { window.__trainingSteps = 8; }")
            page.evaluate("() => { window.__trainingServer = 'trained'; }")
            minute(4)
            charts.get_by_role("img", name=re.compile("8 steps shown")).wait_for(timeout=5000)
            page.clock.run_for(180_000)
            assert len(_calls(page, "training_status")) == 4  # the job ended: no read by itself

            charts.get_by_text(f"The numbers of the curve of {run_id}").focus()
            page.keyboard.press("Enter")
            numbers = charts.get_by_role("table", name=f"Training values of {run_id}")
            numbers.wait_for(timeout=5000)
            assert numbers.get_by_role("row").count() == 9
            best = charts.get_by_role("table", name=f"Validation values of {run_id}")
            assert best.get_by_role("row").nth(2).get_by_role("cell").all_inner_texts() == [
                "2",
                "0.9 (best)",
            ]
            _no_axe_violations(page)
        finally:
            ctx.close()
            browser.close()


def test_training_evaluation_by_keyboard(desktop_server_url: str) -> None:
    """Training, a checkpoint's Evaluate: the packaging command is confirmed first (focus on
    Cancel, Escape runs nothing, a refusal stays in the dialog), then New experiment opens with
    the focus on what it was given, and from there New evaluation with server, model and archive
    filled in; nothing is planned or submitted. No serious axe finding."""
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        _require_or_skip(f"Playwright unavailable: {exc}")
        return

    with sync_playwright() as p:
        browser, ctx, page = _open_training_page(p, desktop_server_url)
        try:
            run_id = _start_training(page)
            followed = page.get_by_role("region", name=f"Training {run_id}", exact=True)
            page.evaluate("() => { window.__trainingServer = 'trained'; }")
            followed.get_by_role("button", name=f"Refresh {run_id}").focus()
            page.keyboard.press("Enter")

            evaluate = followed.get_by_role("button", name="Evaluate ckpt-2.bin")
            evaluate.wait_for(timeout=5000)
            dialog = page.get_by_role("alertdialog")
            evaluate.focus()
            page.keyboard.press("Enter")
            dialog.wait_for(timeout=5000)
            assert _active(page) == "Cancel"
            asked = _calls(page, "training_package_command")[-1]["args"]
            assert asked["out"] == "/scratch/coperceive/results/training"
            command = f"coperceive model package --run-id={run_id} --checkpoint=ckpt-2.bin"
            assert command in dialog.inner_text() and "submits nothing" in dialog.inner_text()
            _no_axe_violations(page)
            page.keyboard.press("Escape")
            dialog.wait_for(state="detached", timeout=5000)
            assert _calls(page, "training_package_checkpoint") == []
            page.evaluate("() => { window.__packageFails = true; }")
            page.keyboard.press("Enter")
            dialog.wait_for(timeout=5000)
            page.keyboard.press("Tab")
            page.keyboard.press("Enter")
            dialog.get_by_text("did not package it: disk full.").wait_for(timeout=5000)
            page.keyboard.press("Escape")
            dialog.wait_for(state="detached", timeout=5000)
            page.evaluate("() => { window.__packageFails = false; }")
            evaluate.focus()
            page.keyboard.press("Enter")
            dialog.wait_for(timeout=5000)
            page.keyboard.press("Tab")
            page.keyboard.press("Enter")
            note = page.get_by_role("region", name="Checkpoint from a training")
            note.wait_for(timeout=5000)
            focused = "() => document.activeElement?.getAttribute('aria-label')"
            focused += " === 'Checkpoint from a training'"
            page.wait_for_function(focused, timeout=5000)
            assert _calls(page, "training_package_checkpoint")[-1]["args"]["command"] == command
            packed = f"/scratch/coperceive/results/training-packages/{run_id}-ckpt-2.zip"
            assert f"epoch 2 of training {run_id}: faketrain model default" in note.inner_text()
            assert packed in note.inner_text()
            assert "Choose the dataset and scenes" in note.inner_text()
            _no_axe_violations(page)

            # The form that takes any model of the plugin, also one New experiment does not list.
            page.keyboard.press("Tab")
            assert _active(page) == "Use New evaluation instead"
            page.keyboard.press("Enter")
            filled = page.get_by_role("region", name="Checkpoint from a training").filter(
                has_text="are filled in."
            )
            filled.wait_for(timeout=5000)
            assert page.get_by_label("Model key", exact=True).input_value() == "default"
            checkpoint = page.get_by_label("Checkpoint (inside data/code folders)", exact=True)
            assert checkpoint.input_value() == packed
            _no_axe_violations(page)
            for never in ("build_run_plan", "save_run_plan", "submit_run_plan"):
                assert _calls(page, never) == []
        finally:
            ctx.close()
            browser.close()


def test_training_checkpoints_resume_and_restart_by_keyboard(desktop_server_url: str) -> None:
    """Training, after a submission: no checkpoint yet is said as such, a lost connection
    keeps what the page shows, a failed job says where its logs are (only the scheduler's when
    it stopped before its run folder), the checkpoint table marks the best one, Resume goes
    through the same two confirmed steps as a run of its own, the trainings are there again
    after a restart, and a resume of a resume asks for the consent to unpickle again. No
    serious axe finding."""
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        _require_or_skip(f"Playwright unavailable: {exc}")
        return

    with sync_playwright() as p:
        browser, ctx, page = _open_training_page(p, desktop_server_url)
        try:
            run_id = _start_training(page)
            followed = page.get_by_role("region", name=f"Training {run_id}")
            state = followed.get_by_role("status", name=f"State of {run_id}")
            refresh = followed.get_by_role("button", name=f"Refresh {run_id}")
            assert state.inner_text() == "" and _calls(page, "training_status") == []

            def ask(server: str) -> None:
                page.evaluate("(state) => { window.__trainingServer = state; }", server)
                refresh.focus()
                page.keyboard.press("Enter")

            ask("queued")
            state.get_by_text("No checkpoint yet").wait_for(timeout=5000)
            assert "waiting in the queue: Priority" in state.inner_text()
            asked = _calls(page, "training_status")[-1]["args"]
            assert (asked["jobId"], asked["jobName"]) == ("4242", f"train-faketrain-{run_id}")
            folder = _calls(page, "training_checkpoints")[-1]["args"]["out"]
            assert folder == "/scratch/coperceive/results/training"
            ask("lost")
            followed.get_by_role("alert").first.wait_for(timeout=5000)
            assert followed.get_by_role("alert").count() == 2
            assert "waiting in the queue: Priority" in state.inner_text()
            ask("stopped")
            state.get_by_text("FAILED").wait_for(timeout=5000)
            slurm_log = f"/scratch/coperceive/logs/train-faketrain-{run_id}-4242.err"
            assert "It ended before the training started." in state.inner_text()
            assert slurm_log in state.inner_text() and "train.log" not in state.inner_text()
            assert "No checkpoint: the job made no run folder." in state.inner_text()
            ask("failed")
            state.get_by_text("the job finished no epoch").wait_for(timeout=5000)
            log = f"/scratch/coperceive/results/training/{run_id}/train.log"
            assert "exit code 3" in state.inner_text() and log in state.inner_text()
            assert slurm_log in state.inner_text()
            assert followed.get_by_role("alert").count() == 0
            assert followed.get_by_role("table").count() == 0
            ask("trained")
            table = followed.get_by_role("table", name=f"Checkpoints of {run_id}")
            table.wait_for(timeout=5000)
            rows = table.get_by_role("row")
            assert rows.count() == 4
            cells = rows.nth(2).get_by_role("cell").all_inner_texts()
            assert cells[:2] == ["2", "ckpt-2.bin (best)"] and cells[4] == "0.9"
            assert rows.nth(3).get_by_role("cell").nth(4).inner_text() == "None"
            assert "Best checkpoint: ckpt-2.bin" in state.inner_text()
            assert table.get_by_role("button", name=re.compile("^Evaluate ckpt-")).count() == 3

            table.get_by_role("button", name="Resume from ckpt-2.bin").focus()
            page.keyboard.press("Enter")
            assert followed.get_by_label("Epochs in all", exact=True).input_value() == "3"
            options = followed.get_by_label("Plugin options of the resume", exact=True)
            assert options.input_value() == "mode=x y"
            followed.get_by_label("Epochs in all", exact=True).fill("4")
            options.fill("mode=x y\ntrust_checkpoint_pickle=true")
            _no_axe_violations(page)
            followed.get_by_role("button", name="Write the resume's job script…").focus()
            page.keyboard.press("Enter")
            dialog = page.get_by_role("alertdialog")
            dialog.wait_for(timeout=5000)
            assert _active(page) == "Cancel"
            made = _calls(page, "training_resume_request")[-1]["args"]
            assert (made["epochs"], made["checkpoint"]["name"]) == (4, "ckpt-2.bin")
            assert made["request"]["options"] == ["mode=x y", "trust_checkpoint_pickle=true"]
            assert f"--bind=resume_from=/scratch/coperceive/results/training/{run_id}/" in (
                dialog.inner_text()
            )
            page.keyboard.press("Tab")
            page.keyboard.press("Enter")
            submit = page.get_by_role("button", name="Submit training…")
            submit.wait_for(timeout=5000)
            submit.focus()
            page.keyboard.press("Enter")
            dialog.wait_for(timeout=5000)
            page.keyboard.press("Tab")
            page.keyboard.press("Enter")
            dialog.wait_for(state="detached", timeout=5000)
            resumed = _calls(page, "training_submit")[-1]["args"]["request"]["run_id"]
            assert resumed == made["runId"] != run_id

            page.reload(wait_until="networkidle")
            page.get_by_role("button", name=re.compile(r"^Training\b")).first.click()
            headings = page.get_by_role("heading", name=re.compile(r"^Training train-"))
            headings.first.wait_for(timeout=5000)
            assert headings.all_inner_texts() == [f"Training {resumed}", f"Training {run_id}"]
            again = page.get_by_role("region", name=f"Training {resumed}")
            assert "Continues from" in again.inner_text()
            page.evaluate("() => { window.__trainingServer = 'trained'; }")
            again.get_by_role("button", name=f"Refresh {resumed}").focus()
            page.keyboard.press("Enter")
            again.get_by_role("table").wait_for(timeout=5000)
            # The consent given for the first resume is kept with it and not filled in again.
            sent = page.evaluate("() => localStorage.getItem('coperceive-trainings')")
            assert json.loads(sent)[0]["request"]["options"][1] == "trust_checkpoint_pickle=true"
            again.get_by_role("button", name="Resume from ckpt-2.bin").focus()
            page.keyboard.press("Enter")
            options = again.get_by_label("Plugin options of the resume", exact=True)
            assert options.input_value() == "mode=x y"
        finally:
            ctx.close()
            browser.close()


def test_e2e_step_5h_clears_a_server_field_that_stays_empty_after_a_redraw(
    desktop_server_url: str,
) -> None:
    """Step 5h of scripts/desktop/e2e_desktop.py on the real server form, with the step's own
    JavaScript. Two things are replaced: the app's controller (here the page runs the script) and
    the macOS keystrokes (here the browser's keyboard). A field the step has cleared must still be
    empty after the form redraws, so that the next text typed into it stands alone."""
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        _require_or_skip(f"Playwright unavailable: {exc}")
        return

    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx, page = _open_desktop_page(browser, desktop_server_url, "dark")
        checked: list[str] = []

        def eval_js(script: str, *, timeout: int) -> object:
            return page.evaluate(script)

        def type_clear_redraw_type(
            _ctrl: object, focus_and_clear: Callable[[str], None], *_waits: object
        ) -> None:
            for field_id in ("hpc-user", "hpc-partition", "hpc-host"):
                field = page.locator(f"#{field_id}")
                field.focus()
                page.keyboard.type("old-text")
                focus_and_clear(field_id)
                # Another field's change redraws the whole form from the text the form holds.
                page.locator("#hpc-name").fill(f"redraw-{field_id}")
                assert page.locator("#hpc-name").get_attribute("value") == f"redraw-{field_id}"
                assert field.input_value() == "", f"the redraw put old text back into #{field_id}"
                field.focus()
                page.keyboard.type("new-text")
                assert field.input_value() == "new-text"
                checked.append(field_id)

        step = SimpleNamespace(
            current_ctrl=SimpleNamespace(eval_js=eval_js),
            adapter=SimpleNamespace(step5h_os_input_and_edit_shortcuts=type_clear_redraw_type),
        )
        try:
            step_5h_hpc_input_autocap(cast(Any, step))
            assert checked == ["hpc-user", "hpc-partition", "hpc-host"]
        finally:
            ctx.close()
            browser.close()


# "Bring your own model" on New experiment: one registration kept in the page as the desktop
# shell keeps it, a clone that runs until the test ends it, and its output as progress events.
OWN_MODEL_INIT_JS = r"""
(() => {
  const commit = "0123456789abcdef0123456789abcdef01234567";
  const key = "github.com/example-lab/example-model/" + commit;
  const folder = "/data/results/coperceive-models/" + key;
  const command = "sh -c 'the clone script' sh " + folder;
  let listed = false;
  let running = null;
  let report = null;
  let end = () => {};
  const list = () => !listed ? [] : [{
    key, url: "https://github.com/example-lab/example-model.git", commit, package: "example_pkg",
    python: null, setup: null, state: report ? report.state : "not_cloned", report, folder,
    cloneCommand: command, buildCommand: null, problem: null, running,
  }];
  const heard = new Map();
  const progress = new Set();
  const send = (fields) => {
    const payload = { requestId: window.__ownRequest, kind: "model-code", ...fields };
    const event = "cluster-command-progress";
    for (const id of progress) heard.get(id)({ event, id, payload });
  };
  window.__ownCommand = command;
  window.__ownCalls = [];
  window.__ownLine = (line) => send({ event: "output", line });
  window.__ownEnd = (state, message) => {
    running = null;
    report = { step: "clone", state, folder, atMs: 1700000000000, message };
    end(list());
    send({ event: "ended" });
  };
  const internals = window.__TAURI_INTERNALS__;
  const base = internals.invoke;
  internals.transformCallback = (callback) => {
    heard.set(heard.size + 1, callback);
    return heard.size;
  };
  internals.invoke = async (cmd, args) => {
    window.__ownCalls.push({ cmd, args });
    if (cmd === "plugin:event|listen" && args.event === "cluster-command-progress") {
      progress.add(args.handler);
      return args.handler;
    }
    if (cmd === "plugin:event|unlisten") return void progress.delete(args.eventId);
    if (cmd === "model_code_list") return list();
    if (cmd === "model_code_register") {
      const problems = [];
      if (args.code.url.includes("@")) {
        problems.push({ field: "url", message: "The repository address has an '@' in it." });
      }
      if (args.code.commit !== commit) {
        problems.push({ field: "commit", message: "The commit must be the full commit id." });
      }
      listed = problems.length === 0;
      return { codes: list(), problems };
    }
    if (cmd === "model_code_clone") {
      window.__ownRequest = args.requestId;
      running = { step: "clone", requestId: args.requestId };
      return new Promise((resolve) => { end = resolve; });
    }
    return base(cmd, args);
  };
})();
"""


@pytest.mark.parametrize("theme", ["dark", "light"])
def test_own_model_panel_by_keyboard(
    desktop_server_url: str, theme: Literal["dark", "light"]
) -> None:
    """Bring your own model with the keyboard only: refused fields name their reason, the clone
    command is confirmed first (focus on Cancel, Escape sends nothing), Stop is still there
    after the panel was closed and opened again, and the focus is never lost. No serious axe
    finding with the refused form, the dialog, the running command or its result on screen."""
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        _require_or_skip(f"Playwright unavailable: {exc}")
        return

    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context(viewport={"width": 1280, "height": 840}, color_scheme=theme)
        ctx.add_init_script(f"window.__AUDIT_THEME__ = {json.dumps(theme)};")
        ctx.add_init_script(TAURI_INIT_JS)
        ctx.add_init_script(OWN_MODEL_INIT_JS)
        page = ctx.new_page()

        def calls(name: str) -> list[dict[str, Any]]:
            found = page.evaluate("() => window.__ownCalls")
            return [call for call in cast(list[dict[str, Any]], found) if call["cmd"] == name]

        def only_call(name: str) -> dict[str, Any]:
            """The button changes first: the app loads its messaging module before it sends."""
            page.wait_for_function(
                "(name) => window.__ownCalls.some((call) => call.cmd === name)",
                arg=name,
                timeout=5000,
            )
            (call,) = calls(name)
            return call

        def active() -> str:
            script = "() => document.activeElement?.textContent?.trim() ?? ''"
            return cast(str, page.evaluate(script))

        def accessible(state: str) -> None:
            violations = _axe_serious_violations(page)
            assert violations == [], f"axe serious/critical ({theme}, {state}): {violations}"

        try:
            page.goto(f"{desktop_server_url}/#/connect", wait_until="networkidle")
            page.evaluate(f"document.documentElement.dataset.theme = {json.dumps(theme)};")
            page.get_by_role("button", name="New experiment").first.click()
            panel = page.get_by_role("region", name="Bring your own model")
            opener = panel.get_by_role("button", name="Bring your own model…")
            opener.wait_for(timeout=10000)
            assert calls("model_code_list") == []
            opener.focus()
            page.keyboard.press("Enter")

            # A refused form: each reason belongs to its field, and nothing is listed.
            address = panel.get_by_role("textbox", name="Repository address")
            address.wait_for(timeout=5000)
            address.focus()
            page.keyboard.type("https://user@github.com/example-lab/example-model")
            page.keyboard.press("Tab")
            page.keyboard.type("main")
            page.keyboard.press("Enter")
            panel.get_by_role("alert").first.wait_for(timeout=5000)
            for label, reason in (
                ("Repository address", "The repository address has an '@' in it."),
                ("Full commit (40 characters)", "The commit must be the full commit id."),
            ):
                field = panel.get_by_role("textbox", name=label)
                assert field.get_attribute("aria-invalid") == "true"
                described = field.get_attribute("aria-describedby")
                assert page.locator(f'[id="{described}"]').inner_text() == reason
            accessible("refused form")
            commit = "0123456789abcdef0123456789abcdef01234567"
            for label, value in (
                ("Repository address", "https://github.com/example-lab/example-model"),
                ("Full commit (40 characters)", commit),
            ):
                panel.get_by_role("textbox", name=label).focus()
                page.keyboard.press("ControlOrMeta+a")
                page.keyboard.type(value)
            page.keyboard.press("Enter")

            # Escape on the confirmation sends nothing and gives the focus back.
            row = panel.get_by_role("group", name="example-lab/example-model at 0123456789ab")
            row.wait_for(timeout=5000)
            assert "Not cloned" in row.inner_text()
            row.get_by_role("button", name="Clone…").focus()
            page.keyboard.press("Enter")
            dialog = page.get_by_role("alertdialog")
            dialog.wait_for(timeout=5000)
            assert active() == "Cancel"
            assert page.evaluate("() => window.__ownCommand") in dialog.inner_text()
            accessible("clone dialog")
            page.keyboard.press("Escape")
            dialog.wait_for(state="detached", timeout=5000)
            assert calls("model_code_clone") == []
            assert active() == "Clone…"

            # Confirmed: the text on screen is sent, and Stop outlives this panel.
            page.keyboard.press("Enter")
            dialog.wait_for(timeout=5000)
            page.keyboard.press("Tab")
            assert active() == "Clone"
            page.keyboard.press("Enter")
            stop = panel.get_by_role("button", name="Stop waiting")
            stop.wait_for(timeout=5000)
            sent = only_call("model_code_clone")
            assert sent["args"]["command"] == page.evaluate("() => window.__ownCommand")
            assert active() == "Stop waiting"
            opener.focus()
            page.keyboard.press("Enter")
            stop.wait_for(state="detached", timeout=5000)
            page.keyboard.press("Enter")
            stop.wait_for(timeout=5000)
            page.evaluate("() => window.__ownLine('checking the clone')")
            output = panel.get_by_role("log", name="Command output")
            output.wait_for(timeout=5000)
            assert output.inner_text() == "checking the clone"
            accessible("running command")
            stop.focus()
            page.keyboard.press("Enter")
            panel.get_by_role("button", name="Stopping…").wait_for(timeout=5000)
            cancelled = only_call("cancel_cluster_command")
            assert cancelled["args"]["requestId"] == sent["args"]["requestId"]
            page.evaluate("() => window.__ownEnd('unknown', 'Stopped. The state is not known.')")
            row.get_by_text("Stopped. The state is not known.").wait_for(timeout=5000)
            assert "Unknown" in row.inner_text()
            page.wait_for_function(
                "() => document.activeElement?.textContent?.trim() === 'Bring your own model…'",
                timeout=5000,
            )
            accessible("result")
            assert len(calls("model_code_clone")) == len(calls("cancel_cluster_command")) == 1
        finally:
            ctx.close()
            browser.close()
