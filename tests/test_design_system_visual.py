# SPDX-License-Identifier: Apache-2.0
"""Visual regression, font assertions, and traffic-lights layout tests for the v0.1.0 revamp."""

from __future__ import annotations

import json
import os
import re
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any, NoReturn

import pytest
import uvicorn
from coperceive.app.server import create_app

REQUIRED = os.environ.get("COPERCEIVE_E2E_REQUIRED", "") not in {"", "0"}


def _unavailable(reason: str) -> NoReturn:
    if REQUIRED:
        pytest.fail(reason)
    pytest.skip(reason)


try:
    from playwright.sync_api import Browser, Playwright, sync_playwright
    from playwright.sync_api import Error as PlaywrightError
except ImportError:  # pragma: no cover
    if REQUIRED:
        raise
    pytest.skip("playwright is not installed", allow_module_level=True)

_CHROMIUM_ARGS = [
    "--use-gl=angle",
    "--use-angle=swiftshader",
    "--enable-unsafe-swiftshader",
    "--ignore-gpu-blocklist",
]

VIEWPORTS = [
    {"width": 1280, "height": 800},
    {"width": 1600, "height": 1000},
]

THEMES = ["dark", "light"]

SCREENS = ["library", "get_data", "local", "remote", "dataset_view", "settings"]

RICH_FIXTURE_INIT_SCRIPT = """
(() => {
  window.__COPERCEIVE_TEST_ENV__ = true;
  window.__COPERCEIVE_DESKTOP__ = true;
})();
"""

SEED_FIXTURES_EVAL = """
() => {
  const scenes = [
    {
      scene_id: "2021_08_18_23_23_19",
      path: "/Users/researcher/coperceive-data/v2xset/2021_08_18_23_23_19",
      dataset_name: "V2XSet · train",
      town: "Town05",
      duration_s: 19.6,
      agent_count: 4,
      sample_count: 196,
      size_bytes: 342884352,
      has_images: "full",
      has_thumbnail: false,
      map_name: "Carla/Maps/Town05",
      has_map: true,
      is_complete: true,
      is_valid: true
    },
    {
      scene_id: "2021_08_16_22_26_54",
      path: "/Users/researcher/coperceive-data/opv2v/2021_08_16_22_26_54",
      dataset_name: "OPV2V · train",
      town: "Town03",
      duration_s: 16.0,
      agent_count: 3,
      sample_count: 160,
      size_bytes: 289406976,
      has_images: "full",
      has_thumbnail: false,
      map_name: "Carla/Maps/Town03",
      has_map: true,
      is_complete: true,
      is_valid: true
    },
    {
      scene_id: "griffin-drone-01",
      path: "/Users/researcher/coperceive-data/griffin/griffin-drone-01",
      dataset_name: "Griffin · aerial-ground",
      town: "Campus",
      duration_s: 24.2,
      agent_count: 5,
      sample_count: 242,
      size_bytes: 512753664,
      has_images: "full",
      has_thumbnail: false,
      map_name: null,
      has_map: true,
      is_complete: true,
      is_valid: true
    },
    {
      scene_id: "Town05-intersection",
      path: "/Users/researcher/coperceive-data/carla/Town05-intersection",
      dataset_name: "CARLA · synthetic",
      town: "Town05",
      duration_s: 12.8,
      agent_count: 2,
      sample_count: 128,
      size_bytes: 148897792,
      has_images: "preview",
      has_thumbnail: false,
      map_name: "Carla/Maps/Town05",
      has_map: false,
      is_complete: true,
      is_valid: true
    }
  ];

  const storage = {
    library_root: "~/coperceive-data",
    is_configured: true,
    used_bytes: 1503942784,
    free_bytes: 440401920000,
    total_bytes: 1000000000000,
    volume_name: "Macintosh HD",
    scene_count: 4
  };

  window.dispatchEvent(
    new CustomEvent("coperceive-test-library-seed", {
      detail: { scenes, storage }
    })
  );

  const catalog = [
    {
      id: "griffin",
      name: "Griffin",
      description: "Cooperative vehicle and drone perception in CARLA and AirSim.",
      modalities: ["LiDAR", "Camera"],
      agents: "vehicle + drone",
      licence: "MIT",
      licence_url: "https://raw.githubusercontent.com/wang-jh18-SVM/Griffin/main/LICENSE.txt",
      source_url: "https://huggingface.co/datasets/wjh-svm/Griffin",
      paper_url: "https://arxiv.org/abs/2503.06983",
      status: "ready",
      requires_terms: true,
      presets: [
        {
          id: "dev",
          name: "Dev tier",
          description: "Metadata and vehicle LiDAR for the 25 m subset. " +
            "The size is measured when you choose this preset.",
          subset: "25m",
          griffin_preset: "dev",
          open_scene: "Town03-000"
        },
        {
          id: "one-scene",
          name: "One scene with images",
          description: "Town03-000 with camera images. The dataset host stores each camera " +
            "as one zip for the whole 25 m subset, so this downloads those camera archives " +
            "plus metadata and LiDAR, not a Town03-000 slice. Instance-segmentation archives " +
            "are left out. The size is measured when you choose this preset.",
          subset: "25m",
          components: [
            "metadata", "lidar", "drone_camera_front", "drone_camera_back",
            "drone_camera_left", "drone_camera_right", "drone_camera_bottom",
            "vehicle_camera_front", "vehicle_camera_back", "vehicle_camera_left",
            "vehicle_camera_right"
          ].join(","),
          open_scene: "Town03-000"
        },
        {
          id: "full",
          name: "Full 25 m subset",
          description: "Every file in the 25 m subset, including instance-segmentation " +
            "archives. The size is measured when you choose this preset.",
          subset: "25m",
          components: "*",
          open_scene: "Town03-000"
        }
      ]
    },
    {
      id: "opv2v",
      name: "OPV2V",
      description: "Vehicle-to-vehicle perception benchmark.",
      modalities: ["LiDAR", "Camera"],
      agents: "vehicle + vehicle",
      licence: "unknown",
      source_url: "https://github.com/DerrickXuNu/OPV2V",
      paper_url: "https://arxiv.org/abs/2109.07644",
      status: "local-import",
      requires_terms: false,
      notice: "The data licence is not recorded here. Choose a folder you already have, " +
        "then import it. Nothing is downloaded."
    },
    {
      id: "v2xset",
      name: "V2XSet",
      description: "Vehicle and infrastructure perception benchmark.",
      modalities: ["LiDAR", "Camera"],
      agents: "vehicle + infrastructure",
      licence: "unknown",
      source_url: "https://github.com/DerrickXuNu/v2x-vit",
      paper_url: "https://arxiv.org/abs/2203.10638",
      status: "local-import",
      requires_terms: false,
      notice: "The data licence is not recorded here. Choose a folder you already have, " +
        "then import it. Nothing is downloaded."
    },
    {
      id: "v2v4real",
      name: "V2V4Real",
      description: "Real-world vehicle-to-vehicle perception recordings.",
      modalities: ["LiDAR", "Camera"],
      agents: "vehicle + vehicle",
      licence: "unknown",
      source_url: "https://github.com/ucla-mobility/V2V4Real",
      paper_url: "https://arxiv.org/abs/2303.07601",
      status: "planned",
      requires_terms: false,
      notice: "Not available yet. The data licence was not stated in the repository " +
        "README checked on 2026-10-24."
    }
  ];

  window.dispatchEvent(
    new CustomEvent("coperceive-test-catalog-seed", {
      detail: {
        catalog,
        presetBytes: {
          "griffin:dev": 412000000,
          "griffin:full": 6840000000
        }
      }
    })
  );

  const recentRoots = [
    "/Users/researcher/coperceive-data/v2xset/2021_08_18_23_23_19",
    "/Users/researcher/coperceive-data/opv2v/2021_08_16_22_26_54",
    "/Users/researcher/coperceive-data/griffin/drone-intersection-01",
    "/Users/researcher/coperceive-data/carla/Town05_intersection_coop"
  ];

  window.dispatchEvent(
    new CustomEvent("coperceive-test-open-folder-seed", {
      detail: {
        dataRoot: "/Users/researcher/coperceive-data/v2xset/2021_08_18_23_23_19",
        recentRoots
      }
    })
  );

  const hpcProfiles = [
    {
      id: "cluster-a",
      schema_version: 1,
      profile: {
        name: "Delft HPC (DAIC)",
        ssh_alias: "daic-gpu",
        host: "hpc.example.org",
        user: "alice",
        data_roots: ["/data/opencood/v2xset", "/data/opv2v"],
        scratch_template: "/scratch/$USER/coperceive",
        results_root: "/home/alice/results",
        code_roots: ["/home/alice/code/opencood"],
        scheduler: "slurm",
        defaults: {
          partition: "gpu",
          account: "cv-lab",
          qos: "normal",
          gres: "gpu:a100:1",
          time_limit: "02:00:00",
          memory: "32G",
          cpus_per_task: 8
        },
        environment: {
          kind: "conda",
          modules: ["cuda/12.1"],
          interpreter: "/home/alice/miniconda3/envs/coperceive/bin/python",
          container_image: null,
          coperceive_command: ["coperceive"],
          wheelhouse: null,
          compute_has_internet: false
        },
        notes: "Primary computer-vision cluster."
      },
      discovered: {
        partitions: [
          {
            name: "gpu",
            nodes: 14,
            state: "up",
            max_time: "2-00:00:00",
            gres: "gpu:a100:4",
            gpu_types: ["a100"]
          },
          {
            name: "compute",
            nodes: 8,
            state: "up",
            max_time: "1-00:00:00",
            gres: "gpu:l40s:4",
            gpu_types: ["l40s"]
          },
          { name: "short", nodes: 6, state: "up", max_time: "04:00:00", gres: null, gpu_types: [] }
        ],
        gpu_types: ["a100", "l40s"],
        environment: {
          module_system: true,
          conda: "/home/alice/miniconda3/bin/conda",
          virtualenv: null,
          python: "/home/alice/miniconda3/envs/coperceive/bin/python",
          container_runtime: "apptainer",
          coperceive_path: "/home/alice/.local/bin/coperceive",
          coperceive_version: "0.1.0",
          scratch_candidates: ["/scratch/alice"]
        },
        checked_unix: 1730660000
      },
      ssh: {
        alias: "daic-gpu",
        hostname: "hpc.example.org",
        user: "alice",
        port: 22,
        proxy_jump: "jump.example.org",
        proxy_command: null
      }
    },
    {
      id: "tudelft-daic",
      schema_version: 1,
      profile: {
        name: "TU Delft DAIC",
        ssh_alias: "daic",
        host: "login.daic.tudelft.nl",
        user: "researcher",
        data_roots: ["/tudelft.net/staff-umbrella/coperceive/datasets"],
        scratch_template: "/tmp/$USER/coperceive",
        results_root: "/tudelft.net/staff-umbrella/coperceive/results",
        code_roots: [],
        scheduler: "slurm",
        defaults: {
          partition: "general",
          account: null,
          qos: "short",
          gres: "gpu:a40:1",
          time_limit: "04:00:00",
          memory: "32G",
          cpus_per_task: 8
        },
        environment: {
          kind: "container",
          modules: [],
          interpreter: null,
          container_image: "/tudelft.net/staff-umbrella/coperceive/coperceive.sif",
          coperceive_command: ["coperceive"],
          wheelhouse: null,
          compute_has_internet: false
        },
        notes: null
      },
      discovered: {
        partitions: [
          {
            name: "general",
            nodes: 32,
            state: "up",
            max_time: "7-00:00:00",
            gres: "gpu:a40:2",
            gpu_types: ["a40"]
          },
          {
            name: "insy",
            nodes: 12,
            state: "up",
            max_time: "3-00:00:00",
            gres: "gpu:v100:4",
            gpu_types: ["v100"]
          }
        ],
        gpu_types: ["a40", "v100"],
        environment: {
          module_system: true,
          conda: null,
          virtualenv: null,
          python: "/usr/bin/python3",
          container_runtime: "apptainer",
          coperceive_path: "/usr/local/bin/coperceive",
          coperceive_version: "0.1.0",
          scratch_candidates: ["/tmp"]
        },
        checked_unix: 1730658000
      },
      ssh: {
        alias: "daic",
        hostname: "login.daic.tudelft.nl",
        user: "researcher",
        port: 22,
        proxy_jump: null,
        proxy_command: null
      }
    }
  ];

  window.__SEEDED_HPC_PROFILES__ = hpcProfiles;
  window.dispatchEvent(
    new CustomEvent("coperceive-test-hpc-servers-seed", {
      detail: {
        profiles: hpcProfiles,
        hosts: ["daic-gpu", "daic"]
      }
    })
  );
}
"""

SYNTHETIC_DATASET_EVAL = """
() => {
  const scenes = [];
  const statuses = [];
  for (let i = 0; i < 33; i++) {
    const id = "scene_" + String(i).padStart(4, "0");
    const dur = 10.0 + (i % 5) * 2.5;
    const agents = 2 + (i % 3);
    const frames = Math.round(dur * 20);
    scenes.push({
      scene_id: id,
      sample_count: frames,
      duration_s: dur,
      agent_count: agents,
      sensors: {
        sensors: agents * 5,
        camera_samples: frames * agents * 4,
        lidar_samples: frames * agents,
      },
    });
    if (i < 3) {
      statuses.push({
        scene_id: id,
        state: "ready",
        reason: null,
        job_id: "700001",
        prepared_unix: 1730650000,
        scene_dir: "/home/alice/results/coperceive-cache/v2xset/cd4d1b066ed1/train/" + id,
        progress_percent: 100,
        images: "originals",
      });
    } else if (i < 6) {
      statuses.push({
        scene_id: id,
        state: "preparing",
        reason: null,
        job_id: "700001",
        prepared_unix: null,
        scene_dir: null,
        progress_percent: 45 - (i - 3) * 15,
        images: "originals",
      });
    } else {
      statuses.push({
        scene_id: id,
        state: "not_prepared",
        reason: null,
        job_id: null,
        prepared_unix: null,
        scene_dir: null,
        progress_percent: 0,
        images: "originals",
      });
    }
  }

  const srvs = window.__SEEDED_HPC_PROFILES__ || [];
  const profile = srvs[0] || {
    id: "cluster-a",
    schema_version: 1,
    profile: {
      name: "Delft HPC (DAIC)",
      ssh_alias: "daic-gpu",
      host: "hpc.example.org",
      user: "alice",
      data_roots: ["/datasets/v2xset"],
      scratch_template: "/scratch/$USER/coperceive",
      results_root: "/home/alice/results",
      code_roots: ["/home/alice/code/coperceive"],
      scheduler: "slurm",
      defaults: { partition: "gpu", memory: "32G", cpus_per_task: 8, time_limit: "02:00:00" },
      environment: {
        kind: "venv",
        interpreter: "/home/alice/.venv/bin/python",
        coperceive_command: ["/home/alice/.venv/bin/python", "-m", "coperceive"],
      },
    },
    discovered: {
      partitions: [{
        name: "gpu",
        nodes: 12,
        state: "up",
        max_time: "2-00:00:00",
        gres: "gpu:a100:2",
        gpu_types: ["a100"],
      }],
      gpu_types: ["a100"],
      checked_unix: 1730650000,
    },
    ssh: { alias: "daic-gpu", hostname: "hpc.example.org", user: "alice", port: 22 },
  };

  const dataset = {
    schema: "coperceive-cluster-detect-1",
    path: "/datasets/v2xset/train",
    adapter: "v2xset",
    raw_root: "/datasets/v2xset",
    split: "train",
    params: { split: "train" },
    licence: { status: "unknown", spdx: null, notice: "Research use only", links: [] },
    scene_count: 33,
    status: "ok",
    reason: null,
  };

  const indexDoc = {
    schema: "coperceive-cluster-index-1",
    adapter: "v2xset",
    raw_root: "/datasets/v2xset",
    split: "train",
    params: { split: "train" },
    licence: { status: "unknown", spdx: null, notice: "Research use only", links: [] },
    fingerprint: {
      algorithm: "sha1-mtime-size-v1",
      digest: "cd4d1b066ed1",
      entries: 33,
      truncated: false,
    },
    cache: { relative_path: "coperceive-cache/v2xset/cd4d1b066ed1/train" },
    scene_count: 33,
    scenes,
    errors: [],
    truncated: false,
    elapsed_ms: 320,
    storage_estimate_bytes: 4800000000,
    storage_estimate_label: "~4.8 GB",
  };

  const submittedJobs = [
    {
      jobId: "700001",
      planId: "plan-v2xset-train",
      jobName: "coperceive-prepare-v2xset",
      scenes: "all",
      state: "running",
      reason: null,
    },
  ];

  window.dispatchEvent(
    new CustomEvent("coperceive-open-dataset", {
      detail: {
        profile,
        dataset,
        indexDoc,
        statuses,
        submittedJobs,
        cacheRoot: "/home/alice/results/coperceive-cache/v2xset/cd4d1b066ed1/train",
        selectedSceneId: "scene_0000",
      }
    })
  );
}
"""


def _bundle_dir() -> Path | None:
    wanted = os.environ.get("COPERCEIVE_WEB_DIST")
    if wanted:
        chosen = Path(wanted).expanduser()
        if (chosen / "index.html").is_file():
            return chosen
    packaged = Path(__file__).resolve().parents[1] / "coperceive" / "app" / "static"
    return packaged if (packaged / "index.html").is_file() else None


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture(scope="module")
def app_url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    bundle = _bundle_dir()
    if bundle is None:
        _unavailable("no web bundle built in coperceive/app/static")
    root = tmp_path_factory.mktemp("visual_root")
    app = create_app(root=root, token=None, static=bundle)
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, name="visual-server", daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started, "uvicorn did not start"
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)


@pytest.fixture(scope="module")
def playwright_instance() -> Iterator[Playwright]:
    with sync_playwright() as instance:
        yield instance


@pytest.fixture(scope="module")
def visual_browser(playwright_instance: Playwright) -> Iterator[Browser]:
    try:
        launched = playwright_instance.chromium.launch(headless=True, args=_CHROMIUM_ARGS)
    except PlaywrightError as exc:
        _unavailable(f"chromium cannot start: {exc}")
    yield launched
    launched.close()


@pytest.fixture(scope="module")
def screenshots_dir() -> Path:
    shots = Path(__file__).resolve().parents[1] / "tests" / ".artifacts" / "design-screenshots"
    shots.mkdir(parents=True, exist_ok=True)
    return shots


def test_visual_revamp_screens_and_traffic_lights_no_overlap(
    visual_browser: Browser, app_url: str, screenshots_dir: Path
) -> None:
    """Verifies each screen with realistic fixture data in dark and light themes at 1280x800

    and 1600x1000, asserts bundled Geist & Geist Mono fonts, captures empty states, and
    verifies zero overlap with macOS traffic lights (x < 74px) in expanded & collapsed states.
    """
    for vp in VIEWPORTS:
        w, h = vp["width"], vp["height"]
        context = visual_browser.new_context(viewport={"width": w, "height": h})
        page = context.new_page()

        try:
            page.add_init_script(RICH_FIXTURE_INIT_SCRIPT)
            page.goto(f"{app_url}/#/connect", wait_until="networkidle")
            page.wait_for_selector(".c-sidebar", timeout=15000)

            page.evaluate("document.documentElement.dataset.theme = 'dark';")
            page.evaluate(SEED_FIXTURES_EVAL)
            page.wait_for_timeout(150)

            # 1. Assert computed font-family includes Geist and Geist Mono, and check fonts ready
            fonts_ready = page.evaluate("""async () => {
                await document.fonts.ready;
                const brand = document.querySelector('.brand-wordmark');
                const loaded = [...document.fonts]
                    .filter(f => f.status === 'loaded')
                    .map(f => f.family.replace(/['"]/g, ''));
                return {
                    bodyFont: window.getComputedStyle(document.body).fontFamily,
                    wordmarkFont: brand ? window.getComputedStyle(brand).fontFamily : '',
                    geist: document.fonts.check('13px "Geist"'),
                    geistMono: document.fonts.check('13px "Geist Mono"'),
                    hasLoadedGeist: loaded.some(f => f.includes('Geist') && !f.includes('Mono')),
                    hasLoadedGeistMono: loaded.some(f => f.includes('Geist Mono')),
                };
            }""")
            assert "Geist" in fonts_ready["bodyFont"], (
                f"Expected 'Geist' in body font-family, got: {fonts_ready['bodyFont']}"
            )
            assert "Geist Mono" in fonts_ready["wordmarkFont"], (
                f"Expected 'Geist Mono' in .brand-wordmark font-family, "
                f"got: {fonts_ready['wordmarkFont']}"
            )
            assert fonts_ready["geist"], "document.fonts.check('13px \"Geist\"') returned False"
            assert fonts_ready["geistMono"], (
                "document.fonts.check('13px \"Geist Mono\"') returned False"
            )
            assert fonts_ready["hasLoadedGeist"], (
                "document.fonts does not contain a loaded 'Geist' face"
            )
            assert fonts_ready["hasLoadedGeistMono"], (
                "document.fonts does not contain a loaded 'Geist Mono' face"
            )

            # 2. Check traffic light safe zone: traffic light spacer exists and spans >= 68px
            spacer = page.locator(".traffic-lights-spacer")
            assert spacer.count() > 0, "Traffic lights spacer must exist"
            box = spacer.first.bounding_box()
            assert box is not None, "Spacer must be rendered"
            assert box["width"] >= 68, (
                f"Traffic lights spacer width is {box['width']}, expected >= 68"
            )
            assert box["x"] <= 1, f"Traffic lights spacer must start at left edge, got x={box['x']}"

            # Check wordmark position in expanded sidebar: right of traffic lights (x >= 74)
            wordmark = page.locator(".c-sidebar .brand-wordmark")
            assert wordmark.count() > 0, "Brand wordmark must exist in sidebar"
            wm_box = wordmark.first.bounding_box()
            assert wm_box is not None, "Wordmark must have a bounding box"
            assert wm_box["x"] >= 74, (
                f"Brand wordmark x={wm_box['x']} overlaps with traffic lights safe zone (0..74px)!"
            )

            # Check hide-sidebar button is on the right of the wordmark (also x >= 74)
            hide_btn = page.locator(".c-sidebar button[aria-label*='Toggle sidebar']")
            assert hide_btn.count() > 0
            hb_box = hide_btn.first.bounding_box()
            assert hb_box is not None
            assert hb_box["x"] > wm_box["x"], (
                f"Hide sidebar button x={hb_box['x']} should be right of wordmark x={wm_box['x']}"
            )

            if w == 1280 and h == 800:
                top_left_exp = screenshots_dir / "top_left_expanded.png"
                page.screenshot(
                    path=str(top_left_exp),
                    clip={"x": 0, "y": 0, "width": 320, "height": 56},
                )
                assert top_left_exp.is_file()

            # 3. Test every screen with realistic fixture data in dark and light themes
            for theme in THEMES:
                page.evaluate(f"document.documentElement.dataset.theme = '{theme}';")
                page.wait_for_timeout(120)

                for screen in SCREENS:
                    if screen == "library":
                        page.locator("button[role=tab]", has_text="Library").click()
                        page.evaluate(SEED_FIXTURES_EVAL)
                        page.wait_for_timeout(180)
                    elif screen == "get_data":
                        page.locator("button[role=tab]", has_text="Get Data").click()
                        page.evaluate(SEED_FIXTURES_EVAL)
                        page.wait_for_timeout(180)
                    elif screen == "local":
                        page.locator("button[role=tab]", has_text="Open Folder").click()
                        page.evaluate(SEED_FIXTURES_EVAL)
                        page.wait_for_timeout(180)
                    elif screen == "remote":
                        page.locator(".c-sidebar button", has_text="Servers").first.click()
                        page.evaluate(SEED_FIXTURES_EVAL)
                        page.wait_for_timeout(180)
                    elif screen == "dataset_view":
                        page.evaluate(SEED_FIXTURES_EVAL)
                        page.evaluate(SYNTHETIC_DATASET_EVAL)
                        page.wait_for_selector("text=Scene · start time", timeout=5000)
                        page.wait_for_timeout(200)
                    elif screen == "settings":
                        page.locator("button[aria-label^='Settings (']").click()
                        page.wait_for_selector(
                            "div[role=dialog][aria-label='Settings']", timeout=5000
                        )
                        page.wait_for_timeout(150)
                        # Assert all settings checkboxes have identical bounding box
                        # size and x position
                        cbs = page.locator(
                            "div[role=dialog][aria-label='Settings'] input[type=checkbox]"
                        ).all()
                        assert len(cbs) >= 4, f"Expected >= 4 settings checkboxes, found {len(cbs)}"
                        valid_boxes = [box for cb in cbs if (box := cb.bounding_box()) is not None]
                        assert len(valid_boxes) == len(cbs), "Some checkboxes had no bounding box"
                        first_box = valid_boxes[0]
                        for i, box in enumerate(valid_boxes[1:], start=1):
                            assert box["width"] == pytest.approx(first_box["width"], abs=0.5), (
                                f"Checkbox {i} width {box['width']} differs from "
                                f"checkbox 0 width {first_box['width']}"
                            )
                            assert box["height"] == pytest.approx(first_box["height"], abs=0.5), (
                                f"Checkbox {i} height {box['height']} differs from "
                                f"checkbox 0 height {first_box['height']}"
                            )
                            assert box["x"] == pytest.approx(first_box["x"], abs=0.5), (
                                f"Checkbox {i} x position {box['x']} differs from "
                                f"checkbox 0 x position {first_box['x']}"
                            )

                    shot_path = screenshots_dir / f"{screen}_{theme}_{w}x{h}.png"
                    page.screenshot(path=str(shot_path), full_page=False)
                    assert shot_path.is_file() and shot_path.stat().st_size > 0

                    if screen == "settings":
                        page.locator("button[aria-label='Close settings (Esc)']").click()
                        page.wait_for_timeout(150)

            # 4. Test collapsing sidebar and traffic-lights clearance in collapsed mode
            page.evaluate("document.documentElement.dataset.theme = 'dark';")
            page.locator("button[role=tab]", has_text="Library").click()
            page.evaluate(SEED_FIXTURES_EVAL)
            page.wait_for_timeout(150)

            toggle_btn = page.locator("button[aria-label*='Toggle sidebar']")
            toggle_btn.first.click()
            page.wait_for_timeout(250)

            sidebar = page.locator(".c-sidebar")
            s_box = sidebar.bounding_box()
            assert s_box is not None
            assert s_box["width"] <= 1, f"Sidebar should be collapsed, width={s_box['width']}"

            collapsed_wm = page.locator("header .brand-wordmark")
            assert collapsed_wm.count() > 0
            c_box = collapsed_wm.first.bounding_box()
            assert c_box is not None
            assert c_box["x"] >= 74, (
                f"Collapsed header wordmark x={c_box['x']} overlaps with traffic lights (0..74px)!"
            )

            expand_btn = page.locator(
                "header button[aria-label*='Open sidebar'], "
                "header button[aria-label*='Toggle sidebar']"
            )
            assert expand_btn.count() > 0
            eb_box = expand_btn.first.bounding_box()
            assert eb_box is not None
            assert eb_box["x"] >= 74, (
                f"Collapsed expand button x={eb_box['x']} overlaps with traffic lights (0..74px)!"
            )

            shot_collapsed = screenshots_dir / f"sidebar_collapsed_dark_{w}x{h}.png"
            page.screenshot(path=str(shot_collapsed))
            assert shot_collapsed.is_file()

            if w == 1280 and h == 800:
                top_left_col = screenshots_dir / "top_left_collapsed.png"
                page.screenshot(
                    path=str(top_left_col),
                    clip={"x": 0, "y": 0, "width": 320, "height": 56},
                )
                assert top_left_col.is_file()

            # 5. Capture empty state screenshots at 1280x800
            if w == 1280 and h == 800:
                expand_btn.first.click()
                page.wait_for_timeout(200)
                page.evaluate(
                    """() => {
                      window.dispatchEvent(
                        new CustomEvent("coperceive-test-library-seed", {
                          detail: { scenes: [], storage: null }
                        })
                      );
                      window.dispatchEvent(
                        new CustomEvent("coperceive-test-catalog-seed", {
                          detail: { catalog: [] }
                        })
                      );
                      window.dispatchEvent(
                        new CustomEvent("coperceive-test-open-folder-seed", {
                          detail: { dataRoot: "", recentRoots: [] }
                        })
                      );
                      window.dispatchEvent(
                        new CustomEvent("coperceive-test-hpc-servers-seed", {
                          detail: { profiles: [], hosts: [] }
                        })
                      );
                    }"""
                )
                for empty_screen, tab_label in [
                    ("library", "Library"),
                    ("get_data", "Get Data"),
                    ("local", "Open Folder"),
                    ("remote", "HPC Workspace"),
                ]:
                    if empty_screen == "remote":
                        page.locator(".c-sidebar button", has_text="Servers").first.click()
                    else:
                        page.locator("button[role=tab]", has_text=tab_label).click()
                    page.wait_for_timeout(180)
                    empty_shot = screenshots_dir / f"empty_{empty_screen}_dark_1280x800.png"
                    page.screenshot(path=str(empty_shot), full_page=False)
                    assert empty_shot.is_file()

        finally:
            context.close()

    # 5b. Capture real wired dataset view driven by synthetic OPV2V fixture from
    # e2e_cluster_datasets_app.sh with prepare preview open showing estimate line
    ctx_real = visual_browser.new_context(viewport={"width": 1280, "height": 800})
    real_page = ctx_real.new_page()
    try:
        real_page.add_init_script(RICH_FIXTURE_INIT_SCRIPT)
        real_page.goto(f"{app_url}/#/connect", wait_until="networkidle")
        real_page.evaluate("document.documentElement.dataset.theme = 'dark';")
        real_page.evaluate(SEED_FIXTURES_EVAL)
        real_page.locator(".c-sidebar button", has_text="Servers").first.click()
        real_page.wait_for_timeout(180)
        real_page.evaluate(SYNTHETIC_DATASET_EVAL)
        real_page.wait_for_selector("text=Scene · start time", timeout=5000)
        real_page.wait_for_timeout(200)

        # Open prepare preview modal showing #110 estimate line
        prepare_btn = real_page.locator(
            "button:has-text('Prepare remaining'), button:has-text('Prepare whole')"
        ).first
        prepare_btn.click()
        real_page.wait_for_selector("pre[aria-label='Prepare job script']", timeout=5000)
        real_page.wait_for_selector("text=Estimated time once running", timeout=5000)
        real_page.wait_for_timeout(200)

        real_shot = screenshots_dir / "dataset_view_real_cluster.png"
        real_page.screenshot(path=str(real_shot), full_page=False)
        assert real_shot.is_file() and real_shot.stat().st_size > 0
    finally:
        ctx_real.close()

    # 6. Render reference Claude Design mock at 1600x1000 for side-by-side comparison
    mock_html = (
        Path(__file__).resolve().parents[1]
        / "tests"
        / "fixtures"
        / "design"
        / "HPC Dataset View.dc.html"
    )
    assert mock_html.is_file(), f"Missing design fixture: {mock_html}"
    ctx = visual_browser.new_context(viewport={"width": 1600, "height": 1000})
    mpage = ctx.new_page()
    try:
        mpage.goto(mock_html.as_uri(), wait_until="domcontentloaded")
        mpage.wait_for_timeout(300)
        mock_shot = screenshots_dir / "claude_design_mock_1600x1000.png"
        mpage.screenshot(path=str(mock_shot), full_page=False)
        assert mock_shot.is_file()
    finally:
        ctx.close()


def test_no_personal_identifiers_in_web_src() -> None:
    web_src = Path(__file__).resolve().parents[1] / "web" / "src"
    assert web_src.is_dir(), f"Expected directory {web_src}"
    forbidden = ["nanjaiyalathaa", "ewi.utwente.nl"]
    matches: list[str] = []
    for path in web_src.rglob("*"):
        if path.is_file():
            text = path.read_text(encoding="utf-8", errors="ignore")
            for word in forbidden:
                if word in text:
                    matches.append(f"{path.relative_to(web_src)} contains '{word}'")
    assert not matches, f"Forbidden personal identifiers found in web/src: {matches}"


_CLEAR_LIKE_E2E = """(id) => {
    const el = document.getElementById(id);
    el.focus();
    el.value = '';
    el.dispatchEvent(new Event('input', { bubbles: true }));
}"""


def test_pages_do_not_rerender_controlled_inputs_while_idle(
    visual_browser: Browser, app_url: str
) -> None:
    """A page that publishes its header must not re-render itself in a loop.

    scripts/desktop/e2e_mac.sh clears a field by setting its DOM value and firing `input`,
    then types with System Events. That works only if nothing re-renders the controlled
    input in between: a re-render puts the old state value back, and the typed text lands
    after it ('<old>original-text'). The shell once kept page headers in its own state, so
    each publish re-rendered the page, which published again, without end.
    """
    context = visual_browser.new_context(viewport={"width": 1280, "height": 800})
    page = context.new_page()
    try:
        page.add_init_script(RICH_FIXTURE_INIT_SCRIPT)
        page.goto(f"{app_url}/#/connect", wait_until="networkidle")
        page.wait_for_selector(".c-sidebar", timeout=15000)
        page.evaluate(SEED_FIXTURES_EVAL)

        # Servers -> Add server, the way e2e_mac.sh Step 5h gets there.
        page.locator("nav button", has_text="HPC Workspace").first.click()
        page.locator("button", has_text="Add server").first.click()
        page.wait_for_selector("#hpc-user", timeout=10000)
        # Let start-up work (profile and catalog loads) settle first: a render loop keeps
        # resetting the field, so the check below still catches one; a slow start-up does not.
        page.wait_for_timeout(500)
        page.click("#hpc-user")
        page.keyboard.type("previous")
        page.evaluate(_CLEAR_LIKE_E2E, "hpc-user")
        page.wait_for_timeout(300)
        page.keyboard.type("original-text")
        assert page.input_value("#hpc-user") == "original-text"

        # New evaluation's controlled inputs behave the same.
        page.locator(".c-sidebar button", has_text="New evaluation").first.click()
        page.wait_for_timeout(250)
        page.evaluate(
            """() => window.dispatchEvent(new CustomEvent("coperceive-test-evaluation-seed", {
                detail: { profiles: window.__SEEDED_HPC_PROFILES__ || [], pipelines: [] },
            }))"""
        )
        page.wait_for_selector("#plan-custom", timeout=10000)
        page.wait_for_timeout(500)
        page.click("#plan-custom")
        page.keyboard.type("/data/code/old.py")
        page.evaluate(_CLEAR_LIKE_E2E, "plan-custom")
        page.wait_for_timeout(300)
        page.keyboard.type("/data/code/new.py")
        assert page.input_value("#plan-custom") == "/data/code/new.py"
    finally:
        context.close()


# A saved plan and its generated script, which only a cluster gives the real app. Seeded
# through the screen's test-only event so that the Submit this run card is shown. Every
# value is a placeholder.
_SEED_SAVED_PLAN_EVAL = """(planId) => {
  const profiles = window.__SEEDED_HPC_PROFILES__ || [];
  const none = { path: "", sha256: null, kind: "file", real_path: null };
  const plan = {
    schema: "coperceive-run-plan",
    id: planId,
    created_unix: 1790000000,
    profile_id: profiles[0] ? profiles[0].id : "cluster-a",
    profile_name: "cluster-a",
    pipeline: { id: "builtin:model-a", name: "model-a", version: "1", source: "builtin" },
    argv: ["/opt/venv/bin/python", "-m", "coperceive", "model", "run"],
    environment: {
      kind: "venv",
      modules: [],
      interpreter: "/opt/venv/bin/python",
      container_image: null,
      coperceive_command: ["/opt/venv/bin/python", "-m", "coperceive"],
      wheelhouse: null,
      compute_has_internet: false,
    },
    environment_from_override: false,
    environment_note: "",
    checkpoint: none,
    split: none,
    model: "model-a",
    raw_root: none,
    media_root: none,
    ckpt_root: none,
    eval_protocol: "default",
    work_dir: "/scratch/work",
    staging_seconds: null,
    output_dir: "/data/results/runs/" + planId,
    scratch_dir: "/scratch/job",
    gres: "gpu:1",
    time_estimate: "00:20:00",
    partition_max_time: null,
    checks: [],
    contract_check_script: "#!/bin/bash",
    nothing_submitted: true,
    saved_path: "/data/results/plans/" + planId + ".json",
  };
  const preview = {
    plan_id: planId,
    job_name: "coperceive-run-" + planId,
    partition: "gpu-a",
    walltime: "00:20:00",
    cpus_per_task: 8,
    gres: "gpu:1",
    constraint: null,
    script: "#!/bin/bash\\n#SBATCH --gres=gpu:1\\n",
    preview_hash: "0".repeat(64),
  };
  window.dispatchEvent(new CustomEvent("coperceive-test-evaluation-seed", {
    detail: { profiles, pipelines: [], plan, preview },
  }));
}"""


def test_new_evaluation_node_features_field_under_advanced(
    visual_browser: Browser, app_url: str
) -> None:
    """Submit this run, Advanced: the Node features field has its label and its help text,
    is reached with Tab after the GPU choice, withdraws a generated script when its value
    changes (the script no longer matches the form), and is empty again for a new plan.

    The real app shows the card only for a plan saved on a cluster, so the plan and the
    script are seeded; what the server does with the value is held by the Rust tests.
    """
    context = visual_browser.new_context(viewport={"width": 1280, "height": 900})
    page = context.new_page()
    script = 'pre[aria-label="Submission job script"]'
    try:
        page.add_init_script(RICH_FIXTURE_INIT_SCRIPT)
        page.goto(f"{app_url}/#/connect", wait_until="networkidle")
        page.wait_for_selector(".c-sidebar", timeout=15000)
        page.evaluate(SEED_FIXTURES_EVAL)
        page.locator(".c-sidebar button", has_text="New evaluation").first.click()
        page.wait_for_timeout(250)
        page.evaluate(_SEED_SAVED_PLAN_EVAL, "plan-a")
        page.get_by_role("heading", name="Submit this run").wait_for(timeout=10000)
        page.wait_for_selector(script, timeout=10000)
        summary = "Partition gpu-a · walltime 00:20:00 · GPU: gpu:1 · coperceive-run-plan-a"
        assert page.get_by_text(summary, exact=True).count() == 1

        # The field is under Advanced, named by its label and described by its help text.
        assert page.locator("#submit-constraint").count() == 0
        page.get_by_role("button", name="Advanced", exact=True).click()
        field = page.get_by_label("Node features", exact=True)
        field.wait_for(timeout=10000)
        assert field.get_attribute("id") == "submit-constraint"
        assert field.input_value() == ""
        assert field.get_attribute("placeholder") == "the model's own setting"
        described_by = field.get_attribute("aria-describedby")
        assert described_by == "submit-constraint-help"
        help_text = " ".join(page.locator(f"#{described_by}").inner_text().split())
        assert help_text == (
            "Optional. Feature names of the nodes this run may use, joined by & (all of them) "
            "or | (any of them), for example feata|featb. Leave it empty to keep the model's "
            "own setting."
        )

        # Keyboard: Tab from the GPU choice reaches the field, and typing fills it.
        page.focus("#submit-gres")
        page.keyboard.press("Tab")
        focused = page.evaluate("document.activeElement ? document.activeElement.id : ''")
        assert focused == "submit-constraint"
        assert page.locator(script).count() == 1
        page.keyboard.type("feata|featb")
        assert field.input_value() == "feata|featb"
        # The generated script was made for the old value: it is withdrawn with its
        # confirmation, so the old script cannot be submitted with the new value.
        page.wait_for_selector(script, state="detached", timeout=10000)
        assert page.get_by_role("button", name="Submit job").count() == 0
        assert page.get_by_role("button", name="Generate submission script").count() == 1

        # A new plan starts with an empty field: the value belongs to one submission.
        page.evaluate(_SEED_SAVED_PLAN_EVAL, "plan-b")
        page.get_by_role("heading", name="Plan plan-b").wait_for(timeout=10000)
        page.wait_for_function(
            "() => { const el = document.getElementById('submit-constraint');"
            " return el !== null && el.value === ''; }",
            timeout=10000,
        )
    finally:
        context.close()


# Answers every desktop command New evaluation sends on the way to a submission, records the
# calls, and seeds one server and one pipeline. The script is long, has one very long line and
# holds markup. Names and paths are placeholders.
_CONFIRM_BRIDGE = r"""
() => {
  const steps = [];
  for (let i = 0; i < 400; i += 1) steps.push("echo step " + i);
  const script =
    "#!/bin/bash\n#SBATCH --job-name=coperceive-run-plan-1\n" +
    '<img src=x onerror="window.__confirmProbe = 1">\n' +
    "export LONG=" + "x".repeat(6000) + "\n" + steps.join("\n") + "\n";
  const none = { path: "", sha256: null, kind: "", real_path: null };
  const environment = {
    kind: "none", modules: [], interpreter: null, container_image: null,
    coperceive_command: ["coperceive"], wheelhouse: null, compute_has_internet: false,
  };
  const spec = {
    name: "contract-check", script: "/data/code/pipelines/contract_pipeline.py",
    interpreter: ["/usr/bin/python3"], environment, arguments: [],
    output_contract: "coperceive-pipeline-1", description: "",
  };
  const plan = {
    schema: "coperceive-run-plan-1", id: "plan-1", created_unix: 1, profile_id: "cluster-a",
    profile_name: "Cluster A",
    pipeline: { id: "contract-check", name: "contract-check", version: "", source: "custom" },
    argv: ["/usr/bin/python3", spec.script, "--output-dir", "/data/results/runs/plan-1"],
    environment, environment_from_override: false,
    environment_note: "Environment from the server profile.",
    checkpoint: none, split: none, model: "", raw_root: none, media_root: none, ckpt_root: none,
    model_options: [], eval_protocol: "default", evaluate: false,
    work_dir: "/data/results/runs/plan-1/work", staging_seconds: null,
    output_dir: "/data/results/runs/plan-1", scratch_dir: "/scratch/job", gres: null,
    time_estimate: "00:20:00", partition_max_time: null,
    checks: [{ name: "script", label: "Pipeline script", ok: true, detail: "found", hint: null,
               duration_ms: 1 }],
    contract_check_script: "#!/bin/bash\n", nothing_submitted: true, saved_path: null,
  };
  const answers = {
    get_plugin_python_setting: () => null,
    build_run_plan: () => plan,
    save_run_plan: () => ({ ...plan, saved_path: "/data/results/plans/plan-1.json" }),
    preview_submission: () => ({
      plan_id: "plan-1", job_name: "coperceive-run-plan-1", partition: "gpu-a",
      walltime: "00:20:00", cpus_per_task: 4, gres: "", script, preview_hash: "hash-of-render-1",
    }),
    submit_run_plan: () => {
      if (window.__confirmRefuse) {
        const line = "sbatch: error: no such thing. ";
        throw new Error("The scheduler refused the job. " + line.repeat(150));
      }
      return { job_id: "4242", state: "pending", queue_reason: "Priority", plan_id: "plan-1" };
    },
    job_watch_status: () => ({
      job_id: "4242", plan_id: "plan-1", job_name: "coperceive-run-plan-1", state: "pending",
      queue_reason: "Priority", elapsed: null, time_left: null, node: null,
    }),
    prediction_stream: () => ({
      offset: 0, size: 0, boxes: 0, sources: [], progress: null, idle: true, latest: null,
    }),
  };
  window.__confirmScript = script;
  window.__confirmCalls = [];
  window.__TAURI_INTERNALS__ = {
    invoke: async (command, args) => {
      window.__confirmCalls.push({ command, args });
      if (!(command in answers)) throw new Error("not available in this test: " + command);
      return answers[command]();
    },
  };
  const server = {
    id: "cluster-a", schema_version: 1, discovered: null, ssh: null,
    profile: {
      name: "Cluster A", ssh_alias: "cluster-a", host: "login.example.edu", user: "user",
      data_roots: ["/data/sets"], scratch_template: "/scratch/job", results_root: "/data/results",
      code_roots: ["/data/code"], scheduler: "slurm", environment, notes: null,
      defaults: { partition: "gpu-a", account: null, qos: null, gres: null, time_limit: null,
                  memory: null, cpus_per_task: null },
    },
  };
  const pipeline = {
    id: "contract-check", name: "contract-check", description: "", source: "custom", spec,
    registration_path: "/data/code/pipelines/coperceive-pipeline.json", plugin_manifest: null,
  };
  window.dispatchEvent(new CustomEvent("coperceive-test-evaluation-seed", {
    detail: { profiles: [server], pipelines: [pipeline] },
  }));
}
"""

_CONFIRM_ACTIVE = """
() => {
  const active = document.activeElement;
  if (!active) return "";
  return active.getAttribute("role") === "region" ? "region" : (active.textContent || "").trim();
}
"""

_CONFIRM_MEASURE = """
() => {
  const box = (element) => {
    const r = element.getBoundingClientRect();
    return { left: r.left, top: r.top, right: r.right, bottom: r.bottom };
  };
  const style = (element) => {
    const s = getComputedStyle(element);
    return { color: s.color, background: s.backgroundColor, outline: s.outlineStyle,
             outlineWidth: s.outlineWidth };
  };
  const panel = document.querySelector('[role="alertdialog"]');
  const block = panel.querySelector(".c-confirm-text");
  const pre = block.querySelector("pre");
  const buttons = Array.from(panel.querySelectorAll(".c-confirm-actions button"));
  return {
    viewport: { width: window.innerWidth, height: window.innerHeight },
    panel: box(panel), panelStyle: style(panel),
    where: style(panel.querySelector(".c-confirm-where")),
    block: box(block), blockStyle: style(block), pre: style(pre),
    blockScroll: [block.scrollWidth, block.clientWidth, block.scrollHeight, block.clientHeight],
    cancel: box(buttons[0]), confirm: box(buttons[1]), confirmStyle: style(buttons[1]),
    active: style(document.activeElement),
    text: pre.textContent, images: panel.querySelectorAll("img").length,
  };
}
"""


# The messages block of the open dialog: where it is, whether it scrolls, whether Tab stops there.
_CONFIRM_MESSAGES = """
() => {
  const panel = document.querySelector('[role="alertdialog"]');
  const notes = panel.querySelector(".c-confirm-notes");
  const r = notes.getBoundingClientRect();
  const p = panel.getBoundingClientRect();
  return {
    inside: r.top >= p.top && r.bottom <= p.bottom && r.left >= p.left && r.right <= p.right,
    height: r.height, scrollHeight: notes.scrollHeight, clientHeight: notes.clientHeight,
    tabindex: notes.getAttribute("tabindex"),
    alert: (panel.querySelector('[role="alert"]') || { textContent: "" }).textContent,
    live: panel.querySelectorAll(".c-confirm-live").length,
    confirmDisabled: panel.querySelectorAll(".c-confirm-actions button")[1].disabled,
  };
}
"""

# Covers the page with a layer that opens the dialog on its first click, as an opener at that
# place would, and records every click from then on: its count and what it landed on.
_CONFIRM_OPEN_ON_NEXT_CLICK = """
() => {
  window.__confirmClicks = [];
  const opener = Array.from(document.querySelectorAll("button")).find(
    (button) => (button.textContent || "").trim() === "Submit job…"
  );
  const cover = document.createElement("div");
  cover.id = "opener-under-the-pointer";
  cover.style.cssText = "position: fixed; inset: 0; z-index: 2000;";
  cover.addEventListener("click", () => opener.click(), { once: true });
  document.body.appendChild(cover);
  window.addEventListener("click", (event) => {
    const target = event.target;
    window.__confirmClicks.push({
      count: event.detail, on: target.id || (target.textContent || "").trim().slice(0, 20),
    });
  }, true);
}
"""

# With a layer as high as the highest other dialog of the app over the whole window, is the
# middle of the dialog's Cancel button still the dialog's?
_CONFIRM_ON_TOP = """
() => {
  const panel = document.querySelector('[role="alertdialog"]');
  const r = panel.querySelectorAll(".c-confirm-actions button")[0].getBoundingClientRect();
  const layer = document.createElement("div");
  layer.style.cssText = "position: fixed; inset: 0; z-index: 1100;";
  document.body.appendChild(layer);
  const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
  layer.remove();
  return panel.contains(hit);
}
"""


def _contrast(foreground: str, background: str) -> float:
    """WCAG 2 contrast ratio of two computed `rgb(...)` colours."""

    def luminance(colour: str) -> float:
        channels = [int(part) / 255 for part in re.findall(r"\d+", colour)[:3]]
        linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

    high, low = sorted((luminance(foreground), luminance(background)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def test_new_evaluation_submit_confirmation_dialog(visual_browser: Browser, app_url: str) -> None:
    """The confirmation before a job is submitted, in a real browser.

    Focus starts on Cancel with a visible ring, Tab stays inside, Enter on Cancel and Esc close
    it without a submission and give the focus back, a long script with a 6,000-character line
    stays inside the window at two window sizes, text and buttons meet AA contrast in both
    themes, and a double click on the confirm button submits one job with the hash that came
    with the script on screen, after which the focus is back on the opener. A refused
    submission with a very long reason keeps the dialog open and inside the window with the
    focus on Cancel, the dialog is drawn over a layer as high as the app's other dialogs and
    keeps the Settings shortcut out, and the second click of a double click that opened the
    dialog does not confirm. Every desktop command is answered in the page: nothing leaves it.
    """
    context = visual_browser.new_context(viewport={"width": 1280, "height": 800})
    page = context.new_page()
    try:
        page.add_init_script(RICH_FIXTURE_INIT_SCRIPT)
        page.goto(f"{app_url}/#/connect", wait_until="networkidle")
        page.wait_for_selector(".c-sidebar", timeout=15000)
        page.locator(".c-sidebar button", has_text="New evaluation").first.click()
        page.wait_for_timeout(250)
        page.evaluate(_CONFIRM_BRIDGE)
        page.locator("button", has_text="Check plan").click()
        page.locator("button", has_text="Save plan to cluster").click()
        page.locator("button", has_text="Generate submission script").click()
        opener = page.locator("button", has_text="Submit job…")
        dialog = page.locator('[role="alertdialog"]')
        opener.wait_for(timeout=10000)
        assert dialog.count() == 0, "rendering the script opens no dialog"

        def submissions() -> list[dict[str, Any]]:
            return page.evaluate(
                "() => window.__confirmCalls.filter((call) => call.command === 'submit_run_plan')"
            )

        def check_layout() -> dict[str, Any]:
            seen = page.evaluate(_CONFIRM_MEASURE)
            width, height = seen["viewport"]["width"], seen["viewport"]["height"]
            for name in ("panel", "block", "cancel", "confirm"):
                box = seen[name]
                assert box["left"] >= 0 and box["top"] >= 0, f"{name} starts off screen: {box}"
                assert box["right"] <= width and box["bottom"] <= height, f"{name} is cut: {box}"
            scroll_width, client_width, scroll_height, client_height = seen["blockScroll"]
            assert scroll_width <= client_width, "the long line wraps; nothing scrolls sideways"
            assert scroll_height > client_height, "the script scrolls inside its block"
            assert seen["confirm"]["top"] >= seen["block"]["bottom"], "buttons sit under the block"
            return seen

        # Opened with the keyboard: Cancel has the focus and shows it.
        opener.focus()
        page.keyboard.press("Enter")
        dialog.wait_for(timeout=5000)
        assert page.evaluate(_CONFIRM_ACTIVE) == "Cancel"
        seen = check_layout()
        assert seen["text"] == page.evaluate("() => window.__confirmScript")
        assert seen["images"] == 0 and page.evaluate("() => window.__confirmProbe") is None
        assert (seen["active"]["outline"], seen["active"]["outlineWidth"]) == ("solid", "2px")

        # Tab goes round inside the dialog, in both directions.
        order: list[str] = []
        for _ in range(4):
            page.keyboard.press("Tab")
            order.append(page.evaluate(_CONFIRM_ACTIVE))
        assert order == ["Submit job", "Copy", "region", "Cancel"]
        back: list[str] = []
        for _ in range(3):
            page.keyboard.press("Shift+Tab")
            back.append(page.evaluate(_CONFIRM_ACTIVE))
        assert back == ["region", "Copy", "Submit job"]

        # Enter on Cancel closes it, submits nothing and gives the focus back.
        page.keyboard.press("Shift+Tab")
        assert page.evaluate(_CONFIRM_ACTIVE) == "Cancel"
        page.keyboard.press("Enter")
        dialog.wait_for(state="detached", timeout=5000)
        assert submissions() == []
        assert page.evaluate(_CONFIRM_ACTIVE) == "Submit job…"

        # Opened with the mouse, in each theme and at a small window: same focus, ring and fit.
        axe_path = Path(__file__).resolve().parents[1] / "web" / "node_modules" / "axe-core"
        for theme, size in (("light", (1280, 800)), ("dark", (1280, 800)), ("dark", (900, 560))):
            page.set_viewport_size({"width": size[0], "height": size[1]})
            page.evaluate(f"document.documentElement.dataset.theme = '{theme}';")
            opener.click()
            dialog.wait_for(timeout=5000)
            assert page.evaluate(_CONFIRM_ACTIVE) == "Cancel"
            seen = check_layout()
            assert seen["active"]["outline"] == "solid", "the ring shows after a mouse click too"
            panel = seen["panelStyle"]
            for what, foreground, background in (
                ("title and Cancel", panel["color"], panel["background"]),
                ("sentence", seen["where"]["color"], panel["background"]),
                ("script", seen["pre"]["color"], seen["blockStyle"]["background"]),
                ("confirm", seen["confirmStyle"]["color"], seen["confirmStyle"]["background"]),
            ):
                ratio = _contrast(foreground, background)
                assert ratio >= 4.5, f"{theme}: {what} contrast is {ratio:.2f}:1"
            if (axe_path / "axe.min.js").is_file() and size == (1280, 800):
                page.evaluate((axe_path / "axe.min.js").read_text(encoding="utf-8"))
                results = page.evaluate(
                    """axe.run('[role="alertdialog"]', {
                        runOnly: {
                            type: 'tag',
                            values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']
                        }
                    })"""
                )
                serious = [
                    found
                    for found in results.get("violations", [])
                    if found.get("impact") in ("serious", "critical")
                ]
                assert serious == [], f"{theme}: axe violations in the dialog: {serious}"
            page.keyboard.press("Escape")
            dialog.wait_for(state="detached", timeout=5000)
            assert page.evaluate(_CONFIRM_ACTIVE) == "Submit job…"
        assert submissions() == []

        # A double click on the confirm button submits one job, for the script on screen.
        opener.click()
        dialog.wait_for(timeout=5000)
        dialog.locator(".c-confirm-actions button", has_text="Submit job").dblclick()
        dialog.wait_for(state="detached", timeout=5000)
        page.wait_for_selector("text=Submitted as job", timeout=5000)
        sent = submissions()
        assert len(sent) == 1
        assert sent[0]["args"]["previewHash"] == "hash-of-render-1"
        assert sent[0]["args"]["confirmed"] is True
        # The opener was disabled while the job was on its way; the focus is back on it.
        assert page.evaluate(_CONFIRM_ACTIVE) == "Submit job…"

        # A refused submission with a very long reason, in the small window: the dialog stays
        # open and inside the window, the reason scrolls in its own block, which Tab reaches,
        # and the focus is on Cancel with its ring.
        page.evaluate("() => { window.__confirmRefuse = true; }")
        opener.click()
        dialog.wait_for(timeout=5000)
        assert page.evaluate(_CONFIRM_MESSAGES)["live"] == 1, "the Copy live region is rendered"
        dialog.locator(".c-confirm-actions button", has_text="Submit job").click()
        dialog.locator('[role="alert"]').wait_for(timeout=5000)
        assert len(submissions()) == 2
        assert page.evaluate(_CONFIRM_ACTIVE) == "Cancel"
        seen = check_layout()
        assert seen["active"]["outline"] == "solid"
        messages = page.evaluate(_CONFIRM_MESSAGES)
        assert messages["alert"].startswith("The scheduler refused the job. sbatch: error:")
        assert messages["alert"].endswith("Choose Cancel, then try again.")
        assert len(messages["alert"]) > 4000
        assert messages["inside"] and messages["height"] <= 97, messages
        assert messages["scrollHeight"] > messages["clientHeight"], "the long reason scrolls"
        assert messages["tabindex"] == "0", "a block that scrolls can be reached by keyboard"
        assert messages["confirmDisabled"] is True
        order = []
        for _ in range(4):
            page.keyboard.press("Shift+Tab")
            order.append(page.evaluate(_CONFIRM_ACTIVE))
        assert order[1:] == ["region", "Copy", "Cancel"], order
        assert order[0].startswith("The scheduler refused the job."), "the messages block"
        if (axe_path / "axe.min.js").is_file():
            results = page.evaluate(
                """axe.run('[role="alertdialog"]', {
                    runOnly: {
                        type: 'tag',
                        values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']
                    }
                })"""
            )
            serious = [
                found
                for found in results.get("violations", [])
                if found.get("impact") in ("serious", "critical")
            ]
            assert serious == [], f"axe violations with a long refusal: {serious}"

        # The dialog is the top layer, and the Settings shortcut does nothing while it is open.
        assert page.evaluate(_CONFIRM_ON_TOP) is True
        settings = page.locator('[role="dialog"][aria-label="Settings"]')
        page.keyboard.press("Control+,")
        page.wait_for_timeout(200)
        assert settings.count() == 0
        assert page.evaluate(_CONFIRM_ACTIVE) == "Cancel"

        # Enter on Cancel closes it; the reason is on the page and the focus on the opener.
        page.keyboard.press("Enter")
        dialog.wait_for(state="detached", timeout=5000)
        assert page.evaluate(_CONFIRM_ACTIVE) == "Submit job…"
        assert page.locator("text=The scheduler refused the job.").count() >= 1
        assert len(submissions()) == 2
        # The same shortcut with no dialog open does open Settings, and closes it again.
        page.keyboard.press("Control+,")
        settings.wait_for(timeout=5000)
        page.keyboard.press("Control+,")
        settings.wait_for(state="detached", timeout=5000)

        # A double click whose first click opens the dialog and whose second click lands on
        # the confirm button: nothing is confirmed. The place of the confirm button is
        # measured first, with the dialog open, and the dialog closed again.
        page.evaluate("() => { window.__confirmRefuse = false; }")
        opener.click()
        dialog.wait_for(timeout=5000)
        spot = page.evaluate(_CONFIRM_MEASURE)["confirm"]
        x, y = (spot["left"] + spot["right"]) / 2, (spot["top"] + spot["bottom"]) / 2
        page.keyboard.press("Escape")
        dialog.wait_for(state="detached", timeout=5000)
        page.evaluate(_CONFIRM_OPEN_ON_NEXT_CLICK)
        page.mouse.move(x, y)
        page.mouse.down(click_count=1)
        page.mouse.up(click_count=1)
        dialog.wait_for(timeout=5000)
        page.mouse.down(click_count=2)
        page.mouse.up(click_count=2)
        page.wait_for_timeout(300)
        assert page.evaluate("() => window.__confirmClicks") == [
            {"count": 1, "on": "opener-under-the-pointer"},
            {"count": 0, "on": "Submit job…"},
            {"count": 2, "on": "Submit job"},
        ]
        assert dialog.count() == 1, "the dialog is still open"
        assert len(submissions()) == 2, "the second click of the double click confirmed nothing"
        confirm = dialog.locator(".c-confirm-actions button", has_text="Submit job")
        assert confirm.is_enabled()
        # A click of its own on the same button does confirm.
        confirm.click()
        dialog.wait_for(state="detached", timeout=5000)
        assert len(submissions()) == 3
        assert page.evaluate("() => window.__confirmClicks.at(-1)") == {
            "count": 1,
            "on": "Submit job",
        }
    finally:
        context.close()


# Answers the commands the dataset view and "Update on the cluster…" send: the cluster's copy is
# an older git checkout and the read-only check is ready. Records every call; anything else is
# refused. Names and paths are placeholders.
_CLUSTER_UPDATE_BRIDGE = r"""
() => {
  const folder = "/home/user/my copy";
  const command =
    "git -C '/home/user/my copy' fetch --tags origin && git -C '/home/user/my copy' checkout " +
    "v0.2.0 && /home/user/venv/bin/python -m pip install -e '/home/user/my copy'";
  const status = {
    verdict: "older", found: "0.1.3", appVersion: "0.2.0",
    install: { kind: "git_checkout", location: folder, gitCommit: "0123456789abcdef",
               gitRef: "main" },
    update: command, updateNote: null, hint: null,
    message: "The cluster's coperceive is 0.1.3 (a git checkout of main), older than this app " +
      "(0.2.0).",
  };
  const check = {
    outcome: "ready", message: "", installKind: "git_checkout", location: folder,
    current: "on branch main at 0123456", found: "0.1.3", appVersion: "0.2.0", tag: "v0.2.0",
    command,
  };
  const answers = {
    cluster_coperceive_status: () => status,
    cluster_update_check: () => check,
    cancel_cluster_command: () => null,
  };
  window.__updateCommand = command;
  window.__updateCalls = [];
  window.__TAURI_INTERNALS__ = {
    invoke: async (command, args) => {
      window.__updateCalls.push({ command, args });
      if (!(command in answers)) throw new Error("not available in this test: " + command);
      return answers[command]();
    },
  };
}
"""


def test_cluster_update_dialog_in_the_dataset_view(visual_browser: Browser, app_url: str) -> None:
    """The dataset view's version warning and its "Update on the cluster…", in a real browser.

    The button opens the shared confirmation dialog with the focus on Cancel; once the app's
    check answers, the dialog names the server and its SSH host, the checkout folder, where it
    is now and the release, says that it changes files and submits no job, and shows the exact
    command, with no choice to remember. Esc closes it, stops the check and runs nothing.
    Every desktop command is answered in the page: nothing leaves it.
    """
    context = visual_browser.new_context(viewport={"width": 1280, "height": 800})
    page = context.new_page()
    try:
        page.add_init_script(RICH_FIXTURE_INIT_SCRIPT)
        page.goto(f"{app_url}/#/connect", wait_until="networkidle")
        page.wait_for_selector(".c-sidebar", timeout=15000)
        page.locator(".c-sidebar button", has_text="Servers").first.click()
        page.wait_for_timeout(250)
        page.evaluate(_CLUSTER_UPDATE_BRIDGE)
        page.evaluate(SYNTHETIC_DATASET_EVAL)
        page.wait_for_selector("text=Scene · start time", timeout=10000)
        opener = page.get_by_role("button", name="Update on the cluster…", exact=True)
        opener.wait_for(timeout=10000)
        dialog = page.locator('[role="alertdialog"]')
        assert dialog.count() == 0, "the warning opens no dialog by itself"

        opener.click()
        dialog.wait_for(timeout=5000)
        assert page.evaluate(_CONFIRM_ACTIVE) == "Cancel", "the focus starts on Cancel"
        command = page.evaluate("() => window.__updateCommand")
        page.wait_for_function(
            "(command) => { const pre = document.querySelector('[role=\"alertdialog\"] pre');"
            " return pre !== null && pre.textContent === command; }",
            arg=command,
            timeout=10000,
        )
        text = " ".join(dialog.inner_text().split())
        assert "Update coperceive on the cluster?" in text
        assert "Checkout folder: /home/user/my copy" in text
        assert "Now: on branch main at 0123456, coperceive 0.1.3" in text
        assert "Moves to: release v0.2.0" in text
        assert "This changes files in that folder on the cluster. It does not submit any job." in (
            text
        )
        assert re.search(r"Server: .+ \(.+\)", text), text
        assert dialog.locator("input").count() == 0, "no choice to remember"
        assert re.search("remember|don.t ask", text, re.IGNORECASE) is None
        assert dialog.get_by_role("button", name="Update", exact=True).is_enabled()
        assert page.evaluate(_CONFIRM_ACTIVE) == "Cancel", "still on Cancel with the command"

        page.keyboard.press("Escape")
        dialog.wait_for(state="detached", timeout=5000)
        # The dialog goes at once; the cancel reaches the page's recorder only after the
        # wrapper's lazy import of the Tauri module resolves, which can be after the dialog
        # has gone. Wait for the cancel of the check's request (or fail after 5 s).
        page.wait_for_function(
            "() => { const calls = window.__updateCalls;"
            " const check = calls.find((call) => call.command === 'cluster_update_check');"
            " return check !== undefined && calls.some((call) =>"
            " call.command === 'cancel_cluster_command'"
            " && call.args.requestId === check.args.requestId); }",
            timeout=5000,
        )
        calls: list[dict[str, Any]] = page.evaluate("() => window.__updateCalls")
        names = [call["command"] for call in calls]
        assert "cluster_update_run" not in names, "Esc runs nothing"
        checks = [call for call in calls if call["command"] == "cluster_update_check"]
        cancels = [call for call in calls if call["command"] == "cancel_cluster_command"]
        assert len(checks) == 1
        stopped = [call["args"]["requestId"] for call in cancels]
        assert checks[0]["args"]["requestId"] in stopped, "the check is stopped"
    finally:
        context.close()


_FINISHED_JOB_BRIDGE = r"""
() => {
  const base = window.__TAURI_INTERNALS__.invoke;
  const answers = {
    job_watch_status: () => ({
      job_id: "4242", plan_id: "plan-1", job_name: "coperceive-run-plan-1", state: "completed",
      queue_reason: null, elapsed: "00:01:00", time_left: null, node: null,
    }),
    run_metrics: () => null,
    capsule_command: () => ({ builtin: false, command: null }),
    preview_repro_card: () => ({
      schema: "coperceive-repro-card", schema_version: 1, id: "card-0123456789ab",
      pipeline: { name: "contract-check" }, metrics: null,
      unknown: ["metrics", "checkpoint.sha256"],
    }),
  };
  window.__TAURI_INTERNALS__ = {
    invoke: async (command, args) => {
      if (!(command in answers)) return base(command, args);
      window.__confirmCalls.push({ command, args });
      return answers[command]();
    },
  };
}
"""


def test_job_watch_shows_the_capsule_panel_once_the_job_finished(
    visual_browser: Browser, app_url: str
) -> None:
    """After a job finishes, Job watch offers Show capsule. For a custom pipeline it shows the
    version 1 card built on this computer: no command is offered to run on the cluster. The
    plan id and the submitted time limit are what the panel asks for."""
    context = visual_browser.new_context(viewport={"width": 1280, "height": 800})
    page = context.new_page()
    try:
        page.add_init_script(RICH_FIXTURE_INIT_SCRIPT)
        page.goto(f"{app_url}/#/connect", wait_until="networkidle")
        page.wait_for_selector(".c-sidebar", timeout=15000)
        page.locator(".c-sidebar button", has_text="New evaluation").first.click()
        page.wait_for_timeout(250)
        page.evaluate(_CONFIRM_BRIDGE)
        page.evaluate(_FINISHED_JOB_BRIDGE)
        page.locator("button", has_text="Check plan").click()
        page.locator("button", has_text="Save plan to cluster").click()
        page.locator("button", has_text="Generate submission script").click()
        page.locator("button", has_text="Submit job…").click()
        dialog = page.locator('[role="alertdialog"]')
        dialog.wait_for(timeout=5000)
        dialog.locator(".c-confirm-actions button", has_text="Submit job").click()
        dialog.wait_for(state="detached", timeout=5000)

        watch = page.locator('[aria-label="Job watch"]')
        show = watch.get_by_role("button", name="Show capsule")
        show.wait_for(timeout=10000)
        show.focus()
        page.keyboard.press("Enter")
        region = watch.get_by_role("region", name="Repro card")
        region.wait_for(timeout=5000)
        assert dialog.count() == 0, "a custom pipeline's run runs nothing on the cluster"
        text = region.inner_text()
        assert "Pipeline contract-check." in text
        assert "Not recorded, and left blank in the file" in text
        assert "The checkpoint hash was not recorded." in text
        assert region.get_by_role("button", name="Save repro card").is_visible()
        calls = page.evaluate("() => window.__confirmCalls")
        asked = [call for call in calls if call["command"] == "capsule_command"]
        assert len(asked) == 1
        assert asked[0]["args"]["planId"] == "plan-1"
        assert asked[0]["args"]["timeLimit"] == "00:20:00"
        assert [call["command"] for call in calls].count("preview_repro_card") == 1
        assert all(call["command"] != "preview_capsule" for call in calls)
    finally:
        context.close()


# The experiment builder's desktop commands, answered in the page: the app's saved state (for
# the Settings row), one server, the plan parity fixture's real OpenCOOD model listing, no
# preset, a split with three prepared scenes and one stale, and the mapping, plan, save, render
# and submit of New experiment. The mapping's note is one only an experiment taken from a
# capsule would carry (the screen's experiment states no hash). Names are placeholders.
_EXPERIMENT_BRIDGE = r"""
(listing) => {
  const environment = {
    kind: "none", modules: [], interpreter: null, container_image: null,
    coperceive_command: ["coperceive"], wheelhouse: null, compute_has_internet: false,
  };
  const server = {
    id: "cluster-a", schema_version: 1, discovered: null, ssh: null,
    profile: {
      name: "Cluster A", ssh_alias: "cluster-a", host: "login.example.edu", user: "user",
      data_roots: ["/data/sets"], scratch_template: "/scratch/job", results_root: "/data/results",
      code_roots: ["/data/code"], scheduler: "slurm", environment, notes: null,
      defaults: { partition: "gpu-a", account: null, qos: null, gres: null, time_limit: null,
                  memory: null, cpus_per_task: null },
    },
  };
  const plugin = listing.plugins[0];
  const pipeline = {
    id: "opencood", name: "opencood", description: "", source: "builtin",
    spec: { name: "opencood", script: plugin.manifest, interpreter: ["coperceive"], environment,
            arguments: [], output_contract: "coperceive-pipeline-1", description: "" },
    registration_path: null, plugin_manifest: plugin.manifest, builtin: plugin,
  };
  const relative = "coperceive-cache/v2xset/0123456789ab/test";
  const scene = (id) => ({ scene_id: id, sample_count: 72, duration_s: 7.2, agent_count: 2,
                            sensors: { sensors: 2, camera_samples: 0, lidar_samples: 72 } });
  const index = {
    schema: "coperceive-cluster-index-1", adapter: "v2xset", raw_root: "/data/sets/v2xset",
    split: "test", params: { split: "test" }, licence: null,
    fingerprint: { algorithm: "sha1-mtime-size-v1", digest: "ab", entries: 4, truncated: false },
    cache: { relative_path: relative }, scene_count: 4,
    scenes: ["s3", "s1", "s2", "s4"].map(scene), errors: [], truncated: false, elapsed_ms: 1,
  };
  localStorage.setItem("coperceive-cluster-index-cache", JSON.stringify([
    { profile_id: "cluster-a", adapter: "v2xset", raw_root: "/data/sets/v2xset", split: "test",
      saved_unix: 1700000000, document: index },
  ]));
  const ready = (id) => ({ scene_id: id, state: "ready", reason: null, job_id: null,
                           prepared_unix: 1, scene_dir: id });
  const plan = {
    schema: "coperceive-run-plan-1", id: "plan-7", profile_id: "cluster-a",
    profile_name: "Cluster A",
    eval_protocol: "default", eval_preset: "", evaluate: true, time_estimate: "00:20:00",
    partition_max_time: null, saved_path: null,
    checks: [{ name: "split", label: "Scenes", ok: true, detail: "2 scenes found", hint: null,
               duration_ms: 1 }],
  };
  const script = "#!/bin/bash\n#SBATCH --job-name=coperceive-run-plan-7\n" +
    "srun python -m coperceive model run opencood --scene-ids=s3,s2\n";
  const checkedOverrides = JSON.stringify({
    format: "coperceive-config-overrides", format_version: 1, config: "config.yaml",
    base_sha256: null, overrides: [{ path: ["post", "score"], base: 0.25, value: 0.5 }],
  });
  window.__experimentScript = script;
  window.__experimentCalls = [];
  const saved = {};
  const answers = {
    get_persistent_state: () => ({ ...saved }),
    update_persistent_state: (args) => {
      Object.assign(saved, args.patch);
      return null;
    },
    list_server_profiles: () => [server],
    get_plugin_python_setting: () => null,
    list_pipeline_options: () => [pipeline],
    list_eval_presets: () => ({ presets: [], unavailable: null }),
    dataset_status: () => ({
      schema: "coperceive-cluster-scene-status-1", cache_root: "/data/results/" + relative,
      adapter: "v2xset", raw_root: "/data/sets/v2xset", split: "test", updated_unix: 1,
      scenes: [ready("s1"), ready("s2"), ready("s3"),
               { ...ready("s4"), state: "stale", reason: "raw changed" }],
    }),
    experiment_plan_request: (args) => {
      planned = args.input.code ? { ...plan, ...ownCodePlan } : plan;
      return {
        request: { model: "cobevt-lidar-v2xset" }, gres: null, constraint: null,
        notes: ["checkpoint.md5 is not checked when the app plans the run"],
        overrides_check: args.input.config_overrides
          ? { answer: checkedOverrides, base_sha256: null } : null,
      };
    },
    overrides_check_command: () => "coperceive model overrides --json",
    // The sha256 of the config in the checkpoint: a test may name one.
    overrides_check_run: () => ({
      answer: checkedOverrides, base_sha256: window.__checkedConfig ?? null,
    }),
    build_run_plan: () => planned,
    save_run_plan: () => ({ ...planned, saved_path: "/data/results/plans/plan-7.json" }),
    preview_submission: () => ({
      plan_id: "plan-7", job_name: "coperceive-run-plan-7", partition: "gpu-a",
      walltime: "00:20:00", cpus_per_task: 8, gres: "gpu:1", constraint: null, script,
      preview_hash: "hash-of-render-7",
      ...(planned.code ? { code: { ...planned.code, plugin_python: planned.plugin_python,
                                   allow_partial_weights: false,
                                   trust_checkpoint_pickle: false } } : {}),
    }),
    submit_run_plan: () => ({ job_id: "4242", state: "pending", queue_reason: "Priority",
                              plan_id: "plan-7" }),
    job_watch_status: () => ({
      job_id: "4242", plan_id: "plan-7", job_name: "coperceive-run-plan-7", state: "pending",
      queue_reason: "Priority", elapsed: null, time_left: null, node: null,
    }),
    prediction_stream: () => ({
      offset: 0, size: 0, boxes: 0, sources: [], progress: null, idle: true, latest: null,
    }),
    model_code_list: () => ownModels,
    model_code_register: () => {
      ownModels = [ownModel];
      return { codes: ownModels, problems: [] };
    },
    model_code_clone: () => {
      const report = { step: "clone", state: "cloned", folder: ownFolder, atMs: 1700000000000,
                       message: ownFolder + " is at commit " + ownCommit + " with no changes." };
      ownModels = [{ ...ownModel, state: "cloned", report }];
      return ownModels;
    },
    model_code_build: () => {
      const report = { step: "build", state: "built", folder: ownFolder, atMs: 1700000001000,
                       message: "The compiled modules are in " + ownFolder + ".build/src." };
      ownModels = [{ ...ownModel, state: "built", report }];
      return ownModels;
    },
  };
  // "Bring your own model": one registration, its two commands and the plan of its run.
  const ownCommit = "0123456789abcdef0123456789abcdef01234567";
  const ownKey = "github.com/example-lab/example-model/" + ownCommit;
  const ownFolder = "/data/results/coperceive-models/" + ownKey;
  const ownModel = {
    key: ownKey, url: "https://github.com/example-lab/example-model.git", commit: ownCommit,
    package: "example_pkg", python: "/opt/envs/a/bin/python", setup: "example_pkg/setup.py",
    state: "not_cloned", report: null, folder: ownFolder, problem: null, running: null,
    cloneCommand: "sh -c 'the clone script' sh " + ownFolder,
    buildCommand: "sh -c 'the build script' sh " + ownFolder + " " + ownFolder + ".build",
  };
  const ownCodePlan = {
    argv: ["model", "run", "--option", "code_dir=" + ownFolder, "--option", "code_build=true",
           "--plugin-python", ownModel.python],
    plugin_python: ownModel.python,
    code: { url: ownModel.url, commit: ownCommit, package: "example_pkg", folder: ownFolder,
            build: true, interpreter: "recorded" },
  };
  let planned = plan;
  let ownModels = [];
  window.__TAURI_INTERNALS__ = {
    invoke: async (command, args) => {
      window.__experimentCalls.push({ command, args });
      if (!(command in answers)) throw new Error("not available in this test: " + command);
      return answers[command](args);
    },
  };
}
"""


def test_own_model_is_registered_and_cloned_only_from_the_dialog(
    visual_browser: Browser, app_url: str
) -> None:
    """Bring your own model on New experiment in a real browser, with the keyboard: register,
    read the exact clone command with the focus on Cancel, Esc sends nothing, Clone sends the
    text on screen once. The panel fits a narrow window. Every command is answered in the
    page."""
    fixture = Path(__file__).resolve().parent / "fixtures" / "plan_parity"
    listing = json.loads((fixture / "model_list_no_raw.json").read_text(encoding="utf-8"))
    context = visual_browser.new_context(viewport={"width": 760, "height": 700})
    page = context.new_page()
    try:
        page.add_init_script(RICH_FIXTURE_INIT_SCRIPT)
        page.goto(f"{app_url}/#/connect", wait_until="networkidle")
        page.wait_for_selector(".c-sidebar", timeout=15000)
        page.evaluate(_EXPERIMENT_BRIDGE, listing)
        page.evaluate(
            "() => window.dispatchEvent("
            "new CustomEvent('coperceive-experiment-builder', { detail: true }))"
        )
        page.locator(".c-sidebar button", has_text="New experiment").first.click()
        panel = page.get_by_label("Bring your own model")
        opener = panel.get_by_role("button", name="Bring your own model…")
        opener.wait_for(timeout=10000)
        calls = page.evaluate("() => window.__experimentCalls")
        assert not [call for call in calls if call["command"].startswith("model_code")]
        opener.focus()
        page.keyboard.press("Enter")
        address = "https://github.com/example-lab/example-model"
        panel.get_by_label("Repository address").fill(address)
        page.keyboard.press("Enter")
        clone = panel.get_by_role("button", name="Clone…")
        clone.wait_for(timeout=5000)
        assert panel.get_by_role("button", name="Build…").is_disabled(), "nothing to build yet"
        overflow = panel.evaluate("(el) => el.scrollWidth - el.clientWidth")
        assert overflow <= 0, f"the panel is {overflow} px wider than its column"

        clone.focus()
        page.keyboard.press("Enter")
        dialog = page.locator('[role="alertdialog"]')
        dialog.wait_for(timeout=5000)
        assert page.evaluate(_CONFIRM_ACTIVE) == "Cancel"
        command = dialog.locator("pre").inner_text()
        assert command.startswith("sh -c 'the clone script' sh /data/results/coperceive-models/")
        page.keyboard.press("Escape")
        dialog.wait_for(state="detached", timeout=5000)
        assert page.evaluate(_CONFIRM_ACTIVE) == "Clone…"

        clone.click()
        dialog.wait_for(timeout=5000)
        dialog.locator(".c-confirm-actions button", has_text="Clone").dblclick()
        dialog.wait_for(state="detached", timeout=5000)
        panel.get_by_role("status").wait_for(timeout=5000)
        assert "with no changes." in panel.get_by_role("status").inner_text()
        calls = page.evaluate("() => window.__experimentCalls")
        (sent,) = [call for call in calls if call["command"] == "model_code_clone"]
        assert sent["args"]["command"] == command
    finally:
        context.close()


def test_registered_code_is_built_and_run_by_keyboard(
    visual_browser: Browser, app_url: str
) -> None:
    """From a registration to the confirmation of its run, with the keyboard: clone and build
    (each from its dialog, which opens on Cancel), Use this code and its compiled modules, then
    the job's dialog with the commit, package, interpreter, modules and both trust settings of
    its script. No serious axe finding in the panel or in the two new dialogs. Every command is
    answered in the page, and no job is submitted."""
    root = Path(__file__).resolve().parents[1]
    fixture = root / "tests" / "fixtures" / "plan_parity"
    listing = json.loads((fixture / "model_list_no_raw.json").read_text(encoding="utf-8"))
    axe = root / "web" / "node_modules" / "axe-core" / "axe.min.js"
    if not axe.is_file():
        _unavailable("axe-core is not installed in web/node_modules, so nothing can be checked")
    commit = "0123456789abcdef0123456789abcdef01234567"
    context = visual_browser.new_context(viewport={"width": 1280, "height": 800})
    page = context.new_page()

    def accessible(state: str, selector: str) -> None:
        page.evaluate(axe.read_text(encoding="utf-8"))
        found = page.evaluate("(selector) => axe.run(selector)", selector)
        serious = [
            (item["id"], [node["target"] for node in item["nodes"]])
            for item in found["violations"]
            if item["impact"] in ("serious", "critical")
        ]
        assert serious == [], f"{state}: {serious}"

    try:
        page.add_init_script(RICH_FIXTURE_INIT_SCRIPT)
        page.goto(f"{app_url}/#/connect", wait_until="networkidle")
        page.wait_for_selector(".c-sidebar", timeout=15000)
        page.evaluate(_EXPERIMENT_BRIDGE, listing)
        page.evaluate(
            "() => window.dispatchEvent("
            "new CustomEvent('coperceive-experiment-builder', { detail: true }))"
        )
        page.locator(".c-sidebar button", has_text="New experiment").first.click()
        dataset = page.locator('select[aria-label="Dataset"]')
        dataset.wait_for(timeout=10000)
        dataset.select_option("v2xset|/data/sets/v2xset")
        page.locator("fieldset label").first.wait_for(timeout=5000)
        page.locator('select[aria-label="Model"]').select_option("opencood/cobevt-lidar-v2xset")
        page.locator("#experiment-checkpoint").fill("/data/sets/checkpoints/cobevt.zip")
        panel = page.get_by_label("Bring your own model")
        panel.get_by_role("button", name="Bring your own model…").focus()
        page.keyboard.press("Enter")
        address = panel.get_by_label("Repository address")
        address.wait_for(timeout=5000)
        address.fill("https://github.com/example-lab/example-model")
        page.keyboard.press("Enter")

        dialog = page.locator('[role="alertdialog"]')
        for step, said in (("Clone", "with no changes."), ("Build", "The compiled modules are in")):
            button = panel.get_by_role("button", name=f"{step}…")
            button.wait_for(timeout=5000)
            button.focus()
            page.keyboard.press("Enter")
            dialog.wait_for(timeout=5000)
            assert page.evaluate(_CONFIRM_ACTIVE) == "Cancel"
            if step == "Build":
                assert "the build script" in dialog.locator("pre").inner_text()
                assert "it can do anything your account can" in dialog.inner_text()
                accessible("build dialog", '[role="alertdialog"]')
            dialog.locator(".c-confirm-actions button", has_text=step).focus()
            page.keyboard.press("Enter")
            dialog.wait_for(state="detached", timeout=5000)
            panel.get_by_role("status").filter(has_text=said).wait_for(timeout=5000)

        use = panel.get_by_role("button", name="Use this code")
        use.focus()
        page.keyboard.press("Enter")
        modules = panel.get_by_role("checkbox", name="Use the compiled modules of its build folder")
        modules.wait_for(timeout=5000)
        assert use.get_attribute("aria-pressed") == "true"
        assert not modules.is_checked(), "only when asked"
        modules.focus()
        page.keyboard.press("Space")
        assert modules.is_checked()
        accessible("chosen code", '[aria-label="Bring your own model"]')

        page.get_by_role("button", name="Check plan").focus()
        page.keyboard.press("Enter")
        save = page.get_by_role("button", name="Save plan and show the job script")
        save.wait_for(timeout=5000)
        calls = page.evaluate("() => window.__experimentCalls")
        (mapping,) = [call for call in calls if call["command"] == "experiment_plan_request"]
        code = mapping["args"]["input"]["code"]
        assert (code["commit"], code["package"], code["build"]) == (commit, "example_pkg", True)
        save.focus()
        page.keyboard.press("Enter")
        opener = page.get_by_role("button", name="Submit job…")
        opener.wait_for(timeout=5000)
        opener.focus()
        page.keyboard.press("Enter")
        dialog.wait_for(timeout=5000)
        assert page.evaluate(_CONFIRM_ACTIVE) == "Cancel"
        text = dialog.inner_text()
        for fact in (
            f"at commit {commit}. The job runs this repository's code under your account.",
            "Package: example_pkg.",
            "Interpreter: /opt/envs/a/bin/python, recorded with the clone.",
            "Compiled modules: used",
            "Weights: strict",
            "Pickle: not allowed",
        ):
            assert fact in text, f"{fact} in {text}"
        accessible("job dialog", '[role="alertdialog"]')
        page.keyboard.press("Escape")
        dialog.wait_for(state="detached", timeout=5000)
        assert page.evaluate(_CONFIRM_ACTIVE) == "Submit job…"
        calls = page.evaluate("() => window.__experimentCalls")
        assert not [call for call in calls if call["command"] == "submit_run_plan"]
    finally:
        context.close()


# What a keyboard user is on: the accessible name of the element with the focus.
_FOCUS_NAME = """
() => {
  const active = document.activeElement;
  return active.getAttribute("aria-label") || (active.textContent || "").trim();
}
"""

# The text colour of an element and the first background behind it that is not transparent.
_TEXT_ON_BACKGROUND = """
(selector) => {
  const element = document.querySelector(selector);
  let behind = element;
  while (getComputedStyle(behind).backgroundColor === "rgba(0, 0, 0, 0)") {
    behind = behind.parentElement;
  }
  return [getComputedStyle(element).color, getComputedStyle(behind).backgroundColor];
}
"""


def _accessible_in_both_themes(page: Any, selector: str, danger: str | None = None) -> None:
    """No serious or critical axe violation in ``selector`` in light and in dark, and the red
    text of ``danger`` at 4.5:1 or more on what is behind it. The theme is put back."""
    axe = Path(__file__).resolve().parents[1] / "web/node_modules/axe-core/axe.min.js"
    before = page.evaluate("() => document.documentElement.dataset.theme || ''")
    for theme in ("light", "dark"):
        page.evaluate("(name) => { document.documentElement.dataset.theme = name; }", theme)
        page.wait_for_timeout(250)
        if danger is not None:
            ratio = _contrast(*page.evaluate(_TEXT_ON_BACKGROUND, danger))
            assert ratio >= 4.5, f"{theme}: the problem's contrast is {ratio:.2f}:1"
        if axe.is_file():
            page.evaluate(axe.read_text(encoding="utf-8"))
            results = page.evaluate(
                "(selector) => axe.run(selector, { runOnly: { type: 'tag',"
                " values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'] } })",
                selector,
            )
            serious = [
                found
                for found in results.get("violations", [])
                if found.get("impact") in ("serious", "critical")
            ]
            assert serious == [], f"{theme}: axe violations in {selector}: {serious}"
    page.evaluate("(name) => { document.documentElement.dataset.theme = name; }", before)


def _check_one_override_by_keyboard(page: Any, dialog: Any) -> None:
    """The config overrides step without a mouse: a row is added, a key added and removed, a
    wrong value named at its field, the check's dialog opened, left with Esc and confirmed. The
    step with a problem, the dialog and the checked diff are accessible in both themes."""
    step = '[aria-label="Step 6: Config overrides (optional)"]'

    def press(*keys: str) -> str:
        for key in keys:
            page.keyboard.press(key)
        return page.evaluate(_FOCUS_NAME)

    page.get_by_role("button", name="Add override").focus()
    assert press("Enter") == "Add override"
    page.get_by_label("Override 1, key 1 of the path").wait_for(timeout=5000)
    assert press(*["Shift+Tab"] * 5) == "Override 1, key 1 of the path"
    page.keyboard.type("post")
    assert press("Tab", "Enter", "Shift+Tab") == "Override 1, key 2 of the path"
    page.keyboard.type("score")
    assert press("Tab", "Enter", "Tab") == "Remove key from the end of override 1"
    assert page.get_by_label("Override 1, key 3 of the path").count() == 1
    assert press("Enter") == "Override 1, key 2 of the path", "the focus stays in the row"
    assert page.get_by_label("Override 1, key 3 of the path").count() == 0
    assert press(*["Tab"] * 4) == "Override 1, value"
    page.keyboard.type("0,5")
    value = page.get_by_label("Override 1, value")
    assert value.get_attribute("aria-invalid") == "true"
    keys = page.locator(f'{step} input[aria-label*="of the path"]')
    marked = keys.evaluate_all("(all) => all.map((key) => key.getAttribute('aria-invalid'))")
    assert marked == ["false", "false"], "only the field at fault is announced as invalid"
    assert "Write a number with a point" in page.locator("#override-0-problem").inner_text()
    _accessible_in_both_themes(page, step, danger="#override-0-problem")

    page.keyboard.press("ControlOrMeta+a")
    page.keyboard.type("0.5")
    assert press("Tab", "Tab", "Tab") == "Check overrides on the cluster…"
    page.keyboard.press("Enter")
    dialog.wait_for(timeout=5000)
    assert dialog.locator("pre").inner_text() == "coperceive model overrides --json"
    assert page.evaluate(_FOCUS_NAME) == "Cancel"
    _accessible_in_both_themes(page, '[role="alertdialog"]')
    page.keyboard.press("Escape")
    dialog.wait_for(state="detached", timeout=5000)
    ran = "() => window.__experimentCalls.filter((c) => c.command === 'overrides_check_run').length"
    assert page.evaluate(ran) == 0, "Esc runs nothing"
    assert page.evaluate(_FOCUS_NAME) == "Check overrides on the cluster…"
    page.keyboard.press("Enter")
    dialog.wait_for(timeout=5000)
    dialog.locator("pre").wait_for(timeout=5000)
    assert press("Tab") == "Check overrides"
    page.keyboard.press("Enter")
    dialog.wait_for(state="detached", timeout=5000)
    assert page.evaluate(ran) == 1
    assert page.evaluate(_FOCUS_NAME) == "Check overrides on the cluster…"
    diff = page.get_by_label("Checked config overrides")
    assert "post.score: 0.25 -> 0.5" in diff.inner_text()
    _accessible_in_both_themes(page, step)


def test_an_experiment_file_fills_the_overrides_of_the_plan_and_starts_nothing(
    visual_browser: Browser, app_url: str
) -> None:
    """From choosing an experiment file in New experiment to the plan request: its overrides
    fill the form and its config is named, what the form does not take is listed, and nothing
    runs until the check's own dialog. A file that is no experiment changes nothing, and a
    check that finds another config says so. Every command is answered in the page."""
    fixture = Path(__file__).resolve().parent / "fixtures" / "plan_parity"
    listing = json.loads((fixture / "model_list_no_raw.json").read_text(encoding="utf-8"))
    cases = json.loads((fixture / "cases.json").read_text(encoding="utf-8"))["cases"]
    (case,) = [one for one in cases if one["name"] == "experiment_config_base_sha256"]
    sha = case["experiment"]["config"]["base_sha256"]
    overrides = [{"path": ["post", "score"], "value": 0.5}]
    config = {"base_sha256": sha, "overrides": overrides}
    content = json.dumps({**case["experiment"], "config": config})
    context = visual_browser.new_context(viewport={"width": 760, "height": 700})
    page = context.new_page()

    def choose(name: str, text: str) -> None:
        page.get_by_label("Fill the config overrides from an experiment file").set_input_files(
            {"name": name, "mimeType": "application/json", "buffer": text.encode("utf-8")}
        )

    def check(diff_with: str) -> None:
        page.evaluate("(sha) => { window.__checkedConfig = sha; }", diff_with)
        page.get_by_role("button", name="Check overrides on the cluster…").click()
        dialog = page.locator('[role="alertdialog"]')
        dialog.locator("pre").wait_for(timeout=5000)
        dialog.get_by_role("button", name="Check overrides").click()
        dialog.wait_for(state="detached", timeout=5000)
        page.get_by_label("Checked config overrides").wait_for(timeout=5000)

    try:
        page.add_init_script(RICH_FIXTURE_INIT_SCRIPT)
        page.goto(f"{app_url}/#/connect", wait_until="networkidle")
        page.wait_for_selector(".c-sidebar", timeout=15000)
        page.evaluate(_EXPERIMENT_BRIDGE, listing)
        page.evaluate(
            "() => window.dispatchEvent("
            "new CustomEvent('coperceive-experiment-builder', { detail: true }))"
        )
        page.locator(".c-sidebar button", has_text="New experiment").first.click()
        dataset = page.locator('select[aria-label="Dataset"]')
        dataset.wait_for(timeout=10000)
        dataset.select_option("v2xset|/data/sets/v2xset")
        page.locator("fieldset label").first.wait_for(timeout=5000)
        page.locator('select[aria-label="Model"]').select_option("opencood/cobevt-lidar-v2xset")
        page.locator("#experiment-checkpoint").fill("/data/sets/checkpoints/cobevt.zip")

        before = len(page.evaluate("() => window.__experimentCalls"))
        section = page.get_by_role("region", name="Open an experiment file")
        choose("experiment.json", content)
        left = section.get_by_label("Not taken from the file")
        left.wait_for(timeout=5000)
        assert "Took 1 config override from experiment.json" in section.inner_text()
        assert "checkpoint.file_name: cobevt.zip" in left.inner_text()
        value = page.get_by_label("Override 1, value")
        assert value.input_value() == "0.5"
        written = page.get_by_label("Config of the opened file")
        assert sha in written.inner_text()
        _accessible_in_both_themes(page, '[aria-label="Open an experiment file"]')
        overflow = section.evaluate("(el) => el.scrollWidth - el.clientWidth")
        assert overflow <= 0, f"the opened file is {overflow} px wider than its column"

        choose("other.json", '{"name": "web"}')
        alert = section.get_by_role("alert")
        alert.wait_for(timeout=5000)
        said = "other.json was not used, and nothing on this page was changed."
        assert said in alert.inner_text()
        assert value.input_value() == "0.5"
        assert sha in written.inner_text()
        # The form still holds the first file's overrides, so the page still says what it left out.
        assert "Took 1 config override from experiment.json" in section.inner_text()
        assert "checkpoint.file_name: cobevt.zip" in left.inner_text()
        assert "as experiment.json says" in written.inner_text()
        region = '[aria-label="Open an experiment file"]'
        _accessible_in_both_themes(page, region, danger=f'{region} [role="alert"]')
        calls = page.evaluate("() => window.__experimentCalls")[before:]
        assert calls == [], "reading a file asks the desktop app for nothing"

        check("cd" * 32)
        step = page.get_by_role("region", name="Step 6: Config overrides (optional)")
        assert "This is another config than the one the overrides" in step.inner_text()
        page.locator("#experiment-checkpoint").fill("/data/sets/checkpoints/right.zip")
        assert "Not checked yet for these choices" in step.inner_text()
        check(sha)
        assert "This is another config" not in step.inner_text()
        page.get_by_role("button", name="Check plan").click()
        page.get_by_label("Plan notes").wait_for(timeout=5000)
        calls = page.evaluate("() => window.__experimentCalls")
        (mapping,) = [call for call in calls if call["command"] == "experiment_plan_request"]
        sent = mapping["args"]["input"]
        assert sent["experiment"]["config"] == config
        assert sent["config_overrides"] == '[{"path":["post","score"],"value":0.5}]'
        assert sent["bindings"]["option-checkpoint"] == "/data/sets/checkpoints/right.zip"
    finally:
        context.close()


def test_new_experiment_screen_from_the_setting_to_a_confirmed_job(
    visual_browser: Browser, app_url: str
) -> None:
    """New experiment in a real browser: listed only once its Settings row is turned on, the
    chooser chain from an indexed dataset to a model of the cluster's list, one config
    override typed and checked by keyboard only (both themes, axe), the plan's notes before
    submit, and the shared confirmation dialog with the exact script and the focus on Cancel.
    Esc submits nothing; the confirm button submits one job with the hash of the script on
    screen, and Job watch follows it. Turned off on the screen, the workspace shows New
    evaluation; turned off from another screen, the window stays there. Every desktop command
    is answered in the page."""
    fixture = Path(__file__).resolve().parent / "fixtures" / "plan_parity"
    listing = json.loads((fixture / "model_list_no_raw.json").read_text(encoding="utf-8"))
    context = visual_browser.new_context(viewport={"width": 1280, "height": 800})
    page = context.new_page()
    try:
        page.add_init_script(RICH_FIXTURE_INIT_SCRIPT)
        page.goto(f"{app_url}/#/connect", wait_until="networkidle")
        page.wait_for_selector(".c-sidebar", timeout=15000)
        entry = page.locator(".c-sidebar button", has_text="New experiment")
        assert entry.count() == 0, "not listed while the setting is off"
        page.evaluate(_EXPERIMENT_BRIDGE, listing)
        settings = page.locator("div[role=dialog][aria-label='Settings']")
        builder = settings.locator("label.c-setting-row", has_text="Experiment builder (preview)")
        page.locator("button[aria-label^='Settings (']").click()
        settings.wait_for(timeout=5000)
        builder.locator("input").check()
        entry.first.wait_for(timeout=5000)
        calls = page.evaluate("() => window.__experimentCalls")
        saved = [call for call in calls if call["command"] == "update_persistent_state"]
        assert saved[-1]["args"]["patch"] == {"experiment_builder": True}, "saved, then listed"
        page.locator("button[aria-label='Close settings (Esc)']").click()
        settings.wait_for(state="hidden", timeout=5000)
        entry.first.click()

        dataset = page.locator('select[aria-label="Dataset"]')
        dataset.wait_for(timeout=10000)
        dataset.select_option("v2xset|/data/sets/v2xset")
        scenes = page.locator("fieldset label")
        scenes.first.wait_for(timeout=5000)
        assert scenes.all_inner_texts() == ["s3", "s1", "s2"], "ready scenes in index order"
        scenes.filter(has_text="s1").locator("input").uncheck()
        model = page.locator('select[aria-label="Model"]')
        groups = model.locator("optgroup").evaluate_all("(all) => all.map((group) => group.label)")
        assert groups == ["Trained on v2xset (the scenes' dataset)", "Trained on opv2v"]
        model.select_option("opencood/cobevt-lidar-v2xset")
        page.locator("#experiment-checkpoint").fill("/data/sets/checkpoints/cobevt.zip")
        dialog = page.locator('[role="alertdialog"]')
        _check_one_override_by_keyboard(page, dialog)
        page.get_by_role("button", name="Check plan").click()
        notes = page.get_by_label("Plan notes")
        notes.wait_for(timeout=5000)
        assert "checkpoint.md5 is not checked" in notes.inner_text()
        calls = page.evaluate("() => window.__experimentCalls")
        (mapping,) = [call for call in calls if call["command"] == "experiment_plan_request"]
        sent = mapping["args"]["input"]
        assert sent["experiment"]["split"]["scene_ids"] == ["s3", "s2"]
        assert sent["experiment"]["model"]["key"] == "cobevt-lidar-v2xset"
        assert sent["options"] == [], "the pickle box is off by default"
        assert sent["config_overrides"] == '[{"path":["post","score"],"value":0.5}]'
        assert sent["bindings"] == {
            "scenes": "/data/results/coperceive-cache/v2xset/0123456789ab/test",
            "option-checkpoint": "/data/sets/checkpoints/cobevt.zip",
        }

        page.get_by_role("button", name="Save plan and show the job script").click()
        opener = page.get_by_role("button", name="Submit job…")
        opener.wait_for(timeout=5000)
        assert dialog.count() == 0, "showing the script opens no dialog"
        opener.focus()
        page.keyboard.press("Enter")
        dialog.wait_for(timeout=5000)
        assert page.evaluate(_CONFIRM_ACTIVE) == "Cancel"
        script = page.evaluate("() => window.__experimentScript")
        assert dialog.locator("pre").inner_text() == script
        text = dialog.inner_text()
        assert "Note: checkpoint.md5 is not checked" in text
        assert "post.score: 0.25 -> 0.5" in text, "the checked diff"
        assert "trust_checkpoint_pickle: pickled objects are refused" in text
        page.keyboard.press("Escape")
        dialog.wait_for(state="detached", timeout=5000)
        assert page.evaluate(_CONFIRM_ACTIVE) == "Submit job…"

        opener.click()
        dialog.wait_for(timeout=5000)
        dialog.locator(".c-confirm-actions button", has_text="Submit job").dblclick()
        dialog.wait_for(state="detached", timeout=5000)
        page.get_by_label("Job watch").wait_for(timeout=5000)
        calls = page.evaluate("() => window.__experimentCalls")
        submits = [call for call in calls if call["command"] == "submit_run_plan"]
        assert len(submits) == 1
        assert submits[0]["args"]["previewHash"] == "hash-of-render-7"
        assert submits[0]["args"]["confirmed"] is True

        # Turned off in Settings while the screen is open: the entry goes, and the workspace
        # shows New evaluation in its place.
        page.locator("button[aria-label^='Settings (']").click()
        settings.wait_for(timeout=5000)
        # The row reads the saved setting when it opens: on.
        page.wait_for_function(
            "() => [...document.querySelectorAll('label.c-setting-row')].some((row) =>"
            " row.textContent.includes('Experiment builder (preview)')"
            " && row.querySelector('input').checked)",
            timeout=5000,
        )
        builder.locator("input").uncheck()
        entry.first.wait_for(state="detached", timeout=5000)
        page.locator("button[aria-label='Close settings (Esc)']").click()
        settings.wait_for(state="hidden", timeout=5000)
        dataset.wait_for(state="hidden", timeout=5000)
        current = page.locator(".c-sidebar button[aria-current='page']", has_text="New evaluation")
        current.wait_for(timeout=5000)

        # Turned off while another screen is shown: the window stays on that screen.
        builder_event = (
            "(on) => window.dispatchEvent("
            "new CustomEvent('coperceive-experiment-builder', { detail: on }))"
        )
        page.evaluate(builder_event, True)
        entry.first.click()
        dataset.wait_for(timeout=5000)
        library = page.locator("button[role=tab]", has_text="Library")
        library.click()
        page.evaluate(builder_event, False)
        entry.first.wait_for(state="detached", timeout=5000)
        assert library.get_attribute("aria-selected") == "true", "still on the Library"
    finally:
        context.close()


def test_new_experiment_sends_a_repair_with_the_fault_spec_and_says_it_in_the_dialog(
    visual_browser: Browser, app_url: str
) -> None:
    """The repair fields of New experiment in a real browser: there only with a fault spec, the
    built-in method offered, an option row reached with Tab from the method, the values sent
    beside the experiment as typed, and the repair said in the confirmation, which opens on
    Cancel. No job is submitted."""
    fixture = Path(__file__).resolve().parent / "fixtures" / "plan_parity"
    listing = json.loads((fixture / "model_list_no_raw.json").read_text(encoding="utf-8"))
    cases = json.loads((fixture / "cases.json").read_text(encoding="utf-8"))
    (fault,) = [
        case["perturbation"] for case in cases["cases"] if case["name"] == "experiment_fault_repair"
    ]
    context = visual_browser.new_context(viewport={"width": 1280, "height": 800})
    page = context.new_page()
    try:
        page.add_init_script(RICH_FIXTURE_INIT_SCRIPT)
        page.goto(f"{app_url}/#/connect", wait_until="networkidle")
        page.wait_for_selector(".c-sidebar", timeout=15000)
        page.evaluate(_EXPERIMENT_BRIDGE, listing)
        page.evaluate(
            "() => window.dispatchEvent("
            "new CustomEvent('coperceive-experiment-builder', { detail: true }))"
        )
        page.locator(".c-sidebar button", has_text="New experiment").first.click()
        dataset = page.locator('select[aria-label="Dataset"]')
        dataset.wait_for(timeout=10000)
        dataset.select_option("v2xset|/data/sets/v2xset")
        page.locator("fieldset label").first.wait_for(timeout=5000)
        page.locator('select[aria-label="Model"]').select_option("opencood/cobevt-lidar-v2xset")
        page.locator("#experiment-checkpoint").fill("/data/sets/checkpoints/cobevt.zip")
        method = page.locator("#experiment-repair")
        assert method.count() == 0, "no repair without a fault spec"
        page.locator("label", has_text="Inject the faults of a recorded fault spec").click()
        page.locator("#experiment-faults").fill(fault)
        offered = page.locator("#experiment-repair-names option")
        assert [option.get_attribute("value") for option in offered.all()] == ["bev-grid-search"]
        method.focus()
        page.keyboard.type("bev-grid-search")
        page.get_by_role("button", name="Add repair option", exact=True).click()
        method.focus()
        page.keyboard.press("Tab")
        page.keyboard.type("cell_m")
        page.keyboard.press("Tab")
        page.keyboard.type("0.5 $HOME")
        page.get_by_role("button", name="Check plan").click()
        page.get_by_label("Plan notes").wait_for(timeout=5000)
        calls = page.evaluate("() => window.__experimentCalls")
        (mapping,) = [call for call in calls if call["command"] == "experiment_plan_request"]
        sent = mapping["args"]["input"]
        assert sent["repair"] == {"name": "bev-grid-search", "options": ["cell_m=0.5 $HOME"]}
        assert sent["perturbation"] == fault

        page.get_by_role("button", name="Save plan and show the job script").click()
        page.get_by_role("button", name="Submit job…").click()
        dialog = page.locator('[role="alertdialog"]')
        dialog.wait_for(timeout=5000)
        assert page.evaluate(_CONFIRM_ACTIVE) == "Cancel"
        text = dialog.inner_text()
        assert "Repair: bev-grid-search corrects the faulted poses" in text
        assert "with cell_m=0.5 $HOME." in text
        # The stand-in shell renders no job spec, and without one a repaired run has no capsule.
        assert "are not checked before the run." in text
        assert "the run's capsule records them" not in text
        page.keyboard.press("Escape")
        dialog.wait_for(state="detached", timeout=5000)
        calls = page.evaluate("() => window.__experimentCalls")
        assert not [call for call in calls if call["command"] == "submit_run_plan"]
    finally:
        context.close()
