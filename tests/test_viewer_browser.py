# SPDX-License-Identifier: Apache-2.0
"""The viewer page in a real (headless) browser.

These tests answer what the HTTP tests cannot: that Play moves the timeline, that
choosing a scene re-reads frames, timeline and map for that scene, that the
Predictions block renders an evaluated run, and that each pane says what is
missing instead of staying blank.

The page bundle comes from ``COPERCEIVE_WEB_DIST`` (a ``vite build`` output
directory) and otherwise from the packaged ``coperceive/app/static``. The
packaged bundle can be older than ``web/src``; CI builds a fresh one. Screenshots
go to ``COPERCEIVE_E2E_SHOTS`` when that is set. Without Playwright, or when no
Chromium can start on this machine, the module is skipped with the reason.
"""

from __future__ import annotations

import base64
import contextlib
import csv
import getpass
import hashlib
import io
import json
import os
import re
import shlex
import socket
import struct
import threading
import time
import urllib.request
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal, NoReturn, cast

import numpy as np
import pytest
import uvicorn
from coperceive.adapters.generic import GenericAdapter
from coperceive.adapters.ingest import ingest
from coperceive.adapters.naming import display_names
from coperceive.app.server import create_app
from coperceive.cli import main
from coperceive.dataset_stats.compare import compare_stats, load_stats
from coperceive.dataset_stats.compute import dataset_stats
from coperceive.dataset_stats.report import render_html
from coperceive.dataset_stats.spec import SIDECAR, dump_stats, write_text
from coperceive.demo import create as create_demo
from coperceive.demo.generate import SCENE_ID as DEMO_SCENE
from coperceive.diagnostics import shared_objects
from coperceive.disagreement import DisagreementThresholds
from coperceive.evaluation.box_comparison import (
    DIFFERENCES,
    build_box_comparison,
    render_box_comparison,
)
from coperceive.evaluation.budget_report import table_cells
from coperceive.evaluation.config import DEFAULT_CONFIG
from coperceive.evaluation.evaluate import evaluate_run
from coperceive.evaluation.predictions import PredictionBox, RunMeta, write_run
from coperceive.evaluation.presets import get_preset
from coperceive.hdmap.opendrive import parse_opendrive
from coperceive.hdmap.store import write_map
from coperceive.model import (
    SCHEMA_VERSION,
    Agent,
    AgentType,
    Annotation,
    BoxFrame,
    Clock,
    ImageRef,
    Modality,
    PointCloud,
    Scene,
    Sensor,
    StampedPose,
)
from coperceive.models.capture import FeatureStore
from coperceive.patches.apply import apply_patch, apply_patch_with_keys
from coperceive.patches.export import LabelExport
from coperceive.patches.files import append_entry, append_step, create_patch
from coperceive.patches.format import (
    PatchError,
    load_patch,
    new_patch,
    read_document,
    row_digest,
)
from coperceive.patches.propagate import interpolate_track, propagate_to_agent
from coperceive.patches.queue import library_queue
from coperceive.repro.capsule import card_id, experiment_id
from coperceive.repro.export import ExportRequest, card_text, export_card
from coperceive.ros2.config import BridgeConfig
from coperceive.ros2.live import Limits, LiveSession
from coperceive.se3 import SE3
from coperceive.store import read_scene, write_scene
from coperceive.viewdata import frame_document, pose_times
from PIL import Image

from tests.budget_fixture import ODD_RUNS as ODD_BUDGET_RUNS
from tests.budget_fixture import write_odd_set as write_odd_budget_set
from tests.budget_fixture import write_set as write_budget_set
from tests.contribution_fixture import CLEAN as CONTRIBUTION_CLEAN
from tests.contribution_fixture import RUNS as CONTRIBUTION_RUNS
from tests.contribution_fixture import SCENE as SCENE_CONTRIBUTION
from tests.contribution_fixture import write_set as write_contribution_set
from tests.cooperative import cooperative_scene
from tests.dataset_stats_fixture import agreeing_scene, known_scene, write_root
from tests.disagreement_fixture import disagreement_scene
from tests.eval_fixture import synthetic_predictions
from tests.fault_studio_fixture import CLEAN as STUDIO_CLEAN
from tests.fault_studio_fixture import FAULTED as STUDIO_FAULTED
from tests.fault_studio_fixture import LATE as STUDIO_LATE
from tests.fault_studio_fixture import OTHER_SCENE as SCENE_STUDIO_B
from tests.fault_studio_fixture import REPAIRED as STUDIO_REPAIRED
from tests.fault_studio_fixture import SCENE as SCENE_STUDIO
from tests.fault_studio_fixture import STOPPED as STUDIO_STOPPED
from tests.fault_studio_fixture import write_set as write_studio_set
from tests.label_releases import RELEASES
from tests.opencood_plugin import load
from tests.ros2_live_drive import boxes as live_boxes
from tests.ros2_live_drive import config as live_config
from tests.ros2_live_drive import image as live_image
from tests.ros2_live_drive import live_session, objects, pose1, pose2
from tests.ros2_live_drive import sweep as live_sweep
from tests.test_design_system_visual import _contrast  # pyright: ignore[reportPrivateUsage]
from tests.test_hdmap import _straight  # pyright: ignore[reportPrivateUsage]
from tests.test_repro_capsule import capsule as synthetic_capsule
from tests.test_scene_query_llm import FakeModel, chat

REQUIRED = os.environ.get("COPERCEIVE_E2E_REQUIRED", "") not in {"", "0"}


def _unavailable(reason: str) -> NoReturn:
    """Skip, or fail where the browser tests are the point (CI's e2e job sets the flag)."""
    if REQUIRED:
        pytest.fail(reason)
    pytest.skip(reason)


try:
    from playwright.sync_api import Browser, Locator, Page, Playwright, Route, sync_playwright
    from playwright.sync_api import Error as PlaywrightError
except ImportError:  # pragma: no cover - the dev extra installs it
    if REQUIRED:
        raise
    pytest.skip("playwright is not installed", allow_module_level=True)

# One valid 1x1 PNG (the same bytes as tests/test_app.py), so the strip can decode it.
_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
_CHROMIUM_ARGS = [
    "--use-gl=angle",
    "--use-angle=swiftshader",
    "--enable-unsafe-swiftshader",
    "--ignore-gpu-blocklist",
]
# Scene ids sort so that the page opens on the cooperative scene first.
SCENE_FULL = "Town03-000"  # lidar, an image file, a Town03 map, an evaluated run
SCENE_BARE = "Town06-007"  # 30 samples, no lidar, image rows without files, no Town06 map
BARE_SAMPLES = 30
FILLER_SCENES = tuple(f"Town07-{index:03d}" for index in range(1, 10))  # list length only


def _bundle_dir() -> Path | None:
    """``COPERCEIVE_WEB_DIST`` when set (and it must hold a build), else the packaged page."""
    wanted = os.environ.get("COPERCEIVE_WEB_DIST")
    if wanted:
        chosen = Path(wanted).expanduser()
        if not (chosen / "index.html").is_file():
            pytest.fail(f"COPERCEIVE_WEB_DIST={wanted} has no index.html")
        return chosen
    packaged = Path(__file__).resolve().parents[1] / "coperceive" / "app" / "static"
    return packaged if (packaged / "index.html").is_file() else None


def _bare_scene() -> Scene:
    """A vehicle driving +x for three seconds at 10 Hz, one car ahead of it each sample."""
    poses: list[StampedPose] = []
    annotations: list[Annotation] = []
    images: list[ImageRef] = []
    box = SE3.identity()
    for index in range(BARE_SAMPLES):
        time_us = index * 100_000
        poses.append(StampedPose(time_us, SE3.identity().translation(float(index), 0.0, 0.0)))
        annotations.append(
            Annotation("vehicle", time_us, "1", "car", (8.0, 0.0, 0.8), (4.0, 2.0, 1.6), box, 1.0)
        )
        images.append(
            ImageRef("vehicle", "front", time_us, f"vehicle-side/camera/front/{index:06d}.png")
        )
    vehicle = Agent(
        "vehicle",
        AgentType.VEHICLE,
        tuple(poses),
        platform=(("map_name", "Carla/Maps/Town06"),),
    )
    camera = Sensor(
        "front",
        "vehicle",
        Modality.CAMERA,
        SE3.identity(),
        1920,
        1080,
        1000.0,
        1000.0,
        960.0,
        540.0,
    )
    return Scene(
        schema_version=SCHEMA_VERSION,
        scene_id=SCENE_BARE,
        world_frame="ENU",
        clock=Clock("us", "browser fixture, 10 Hz"),
        agents=(vehicle,),
        sensors=(camera,),
        annotations=tuple(annotations),
        objects=(),
        images=tuple(images),
    )


def _full_scene() -> Scene:
    """The cooperative fixture in Town03 with a second vehicle camera, so the strip's
    one-camera-at-a-time loading is observable."""
    scene = cooperative_scene()
    # Display names as ingest generates them (Vehicle 1, Drone 1, RSU 1); the bare scene has none.
    agents = display_names(
        tuple(
            replace(agent, platform=(*agent.platform, ("map_name", "Carla/Maps/Town03")))
            for agent in scene.agents
        )
    )
    rear = Sensor(
        "cam_rear",
        "vehicle",
        Modality.CAMERA,
        SE3.identity(),
        1280,
        720,
        1000.0,
        1000.0,
        640.0,
        360.0,
    )
    return replace(
        scene,
        scene_id=SCENE_FULL,
        agents=agents,
        sensors=(*scene.sensors, rear),
        images=(
            *scene.images,
            ImageRef("vehicle", "cam_rear", 100_000, "vehicle/cam_rear/0100000.png"),
            ImageRef("vehicle", "cam_front", 200_000, "vehicle/cam_front/0200000.png"),
            ImageRef("vehicle", "cam_rear", 200_000, "vehicle/cam_rear/0200000.png"),
        ),
    )


def _filler_scene(scene_id: str) -> Scene:
    poses = (
        StampedPose(0, SE3.identity()),
        StampedPose(100_000, SE3.identity().translation(1.0, 0.0, 0.0)),
    )
    return Scene(
        schema_version=SCHEMA_VERSION,
        scene_id=scene_id,
        world_frame="ENU",
        clock=Clock("us", "filler"),
        agents=(Agent("vehicle", AgentType.VEHICLE, poses),),
        sensors=(),
        annotations=(),
        objects=(),
    )


def _write_roots(base: Path) -> tuple[Path, Path, Path]:
    """Scenes, maps and predictions roots: one scene with everything, one with little."""
    scenes = base / "scenes"
    full = _full_scene()
    write_scene(full, scenes / SCENE_FULL)
    for image in full.images:
        target = scenes / SCENE_FULL / image.path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(_PNG)
    write_scene(_bare_scene(), scenes / SCENE_BARE)
    for scene_id in FILLER_SCENES:
        write_scene(_filler_scene(scene_id), scenes / scene_id)
    for child in scenes.iterdir():
        if child.is_dir() and (child / "manifest.json").is_file():
            (child / "COMPLETE.json").write_text("{}\n", encoding="utf-8")
    xodr = base / "Town03.xodr"
    _straight(xodr)
    maps = base / "maps"
    write_map(
        parse_opendrive(xodr, sample_step_m=5),
        maps / "Town03",
        map_name="Carla/Maps/Town03",
        source={"licence": "MIT", "note": "browser test fixture"},
    )
    predictions = base / "predictions"
    meta, boxes = synthetic_predictions(full)
    write_run(predictions, meta.run_id, meta, tuple(replace(b, scene_id=SCENE_FULL) for b in boxes))
    report = evaluate_run(
        scenes, predictions, meta.run_id, DEFAULT_CONFIG, created_utc="2026-10-17T00:00:00Z"
    )
    assert report.evaluated == (SCENE_FULL,), report
    return scenes, maps, predictions


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture(scope="module")
def viewer_url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    bundle = _bundle_dir()
    if bundle is None:
        _unavailable("no web bundle: set COPERCEIVE_WEB_DIST to a vite build directory")
    scenes, maps, predictions = _write_roots(tmp_path_factory.mktemp("viewer"))
    app = create_app(root=scenes, token=None, maps=maps, predictions=predictions, static=bundle)
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, name="viewer-e2e", daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started, "uvicorn did not start"
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)


def _launch(playwright: Playwright, args: list[str]) -> Browser:
    try:
        return playwright.chromium.launch(headless=True, args=args)
    except PlaywrightError as exc:  # no browser build or missing system libraries
        _unavailable(f"chromium cannot start here: {str(exc).splitlines()[0]}")


@pytest.fixture(scope="module")
def playwright() -> Iterator[Playwright]:
    """One sync Playwright per module. Its event loop runs for as long as the context is
    open, so a second ``sync_playwright()`` (for another browser) is refused as nested."""
    with sync_playwright() as instance:
        yield instance


@pytest.fixture(scope="module")
def browser(playwright: Playwright) -> Iterator[Browser]:
    launched = _launch(playwright, _CHROMIUM_ARGS)
    yield launched
    launched.close()


@pytest.fixture
def shots(tmp_path_factory: pytest.TempPathFactory) -> Path:
    wanted = os.environ.get("COPERCEIVE_E2E_SHOTS")
    directory = Path(wanted) if wanted else tmp_path_factory.mktemp("shots")
    directory.mkdir(parents=True, exist_ok=True)
    return directory


class _Session:
    """One page on the viewer, with the API calls and page errors it produced."""

    def __init__(self, page: Page, base: str) -> None:
        self.page = page
        self.base = base
        self.requests: list[str] = []
        self.errors: list[str] = []
        page.add_init_script("window.__COPERCEIVE_TEST_ENV__ = true;")
        page.on("request", lambda request: self._record(request.url))
        page.on("pageerror", lambda error: self.errors.append(str(error)))

    def _record(self, url: str) -> None:
        if "/api/" in url:
            self.requests.append(url.split(self.base, 1)[-1])

    def open(self) -> None:
        self.page.goto(f"{self.base}/#/viewer", wait_until="networkidle")
        self.wait_status(SCENE_FULL)

    def status(self) -> str:
        return self.page.locator(".status-line").inner_text()

    def wait_status(self, text: str, timeout_s: float = 10.0) -> str:
        return self.wait_for(
            lambda: text in self.status(), f"status to mention {text!r}", timeout_s
        )

    def wait_for(self, ready: Callable[[], bool], what: str, timeout_s: float = 10.0) -> str:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if ready():
                return self.status()
            self.page.wait_for_timeout(100)
        raise AssertionError(f"waited {timeout_s}s for {what}; status: {self.status()!r}")

    def choose_scene(self, scene_id: str) -> None:
        self.page.locator("#scene-id").click()
        self.page.locator("[role=option]", has_text=scene_id).click()
        self.wait_status(scene_id)

    def slider(self, name: str) -> int:
        value = self.page.locator("[role=slider][aria-label=Sample]").get_attribute(name)
        assert value is not None, name
        return int(value)

    def ticks(self) -> list[str]:
        ticks = self.page.locator(".tick")
        return [ticks.nth(i).inner_text() for i in range(ticks.count())]

    def missing(self) -> list[str]:
        items = self.page.locator(".empty-pill li")
        return [items.nth(i).inner_text() for i in range(items.count())]


@pytest.fixture
def session(browser: Browser, viewer_url: str) -> Iterator[_Session]:
    page = browser.new_page(viewport={"width": 1400, "height": 900})
    page.add_init_script("window.__COPERCEIVE_TEST_ENV__ = true;")
    session = _Session(page, viewer_url)
    session.open()
    yield session
    assert session.errors == [], session.errors
    page.close()


def test_a_stale_restored_scene_falls_back_and_layers_default_on(
    browser: Browser, viewer_url: str
) -> None:
    """A saved session from a removed scene must open an existing scene, not "not found";
    Points and Boxes default on when no explicit layer choice was stored."""
    page = browser.new_page(viewport={"width": 1400, "height": 900})
    page.add_init_script(
        "window.__COPERCEIVE_INITIAL_STATE__ = {last_scene_id: 'synth_001', last_sample_index: 3};"
    )
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(f"{viewer_url}/#/viewer", wait_until="networkidle")
    page.wait_for_selector("#scene-id", timeout=30000)
    session = _Session(page, viewer_url)
    session.wait_for(
        lambda: session.page.locator("#scene-id").inner_text() == SCENE_FULL,
        "the first existing scene",
    )
    text = page.locator("body").inner_text().lower()
    assert "not found" not in text, text
    assert "synth_001" not in text, text
    for layer in ("Points", "Boxes"):
        assert page.get_by_role("switch", name=layer).get_attribute("aria-checked") == "true"
    assert errors == [], errors
    page.close()


def test_play_advances_the_timeline_at_the_recorded_pace(session: _Session, shots: Path) -> None:
    """Play on a 30-sample, 10 Hz scene: the sample index climbs with the clock and the
    button reads Pause meanwhile. Around 3 s the last sample pauses playback again."""
    session.choose_scene(SCENE_BARE)
    assert session.slider("aria-valuemax") == BARE_SAMPLES - 1
    assert session.slider("aria-valuenow") == 0
    # Turn loop OFF to test pausing at the last sample
    session.page.locator("button[aria-label=Loop]").click()
    play = session.page.locator("button[aria-label=Play]")
    start = time.monotonic()  # before the click: the page starts its clock on the click
    play.click()
    assert session.page.locator("button[aria-label=Pause]").count() == 1
    seen: list[tuple[float, int]] = []
    for _ in range(6):
        session.page.wait_for_timeout(300)
        index = session.slider("aria-valuenow")
        seen.append((round(time.monotonic() - start, 2), index))  # elapsed after the read
    session.page.screenshot(path=str(shots / "play.png"))
    values = [index for _, index in seen]
    assert values == sorted(values), seen
    assert len(set(values)) >= 3, seen
    assert values[-1] > values[0], seen
    # 10 Hz at 1x: about ten samples per second, never ahead of the clock.
    for elapsed, index in seen:
        assert index <= int(elapsed * 10) + 2, seen
    session.wait_for(
        lambda: (
            session.page.locator("button[aria-label=Replay]").count() == 1
            or session.page.locator("button[aria-label=Play]").count() == 1
        ),
        "playback to pause on the last sample",
        timeout_s=6.0,
    )
    assert session.slider("aria-valuenow") == BARE_SAMPLES - 1
    assert "sample 30 / 30" in session.page.locator(".clock").inner_text()


def test_playback_has_no_render_stall(session: _Session) -> None:
    """At 1x on the synthetic 10 Hz scene, no rendered-frame gap may exceed 350 ms.

    This catches a main-thread stall (shader recompilation, image decode, layout)
    while playing. The first two gaps after Play are ignored: one-off shader
    compilation/warm-up happens on the first frames, not mid-playback.
    """
    session.choose_scene(SCENE_BARE)
    session.wait_for(lambda: session.slider("aria-valuenow") == 0, "initial sample")
    page = session.page
    page.locator("button[aria-label=Play]").click()
    play_start = page.evaluate("performance.now()")
    page.wait_for_timeout(2200)
    stats = page.evaluate("window.__COPERCEIVE_FRAME_STATS__ || []")
    played = [stat for stat in stats if stat["at"] >= play_start]
    assert len(played) >= 8, played
    gaps = [played[index]["at"] - played[index - 1]["at"] for index in range(1, len(played))][2:]
    assert gaps, played
    assert max(gaps) <= 350, gaps


def test_choosing_a_scene_reloads_frames_timeline_and_map(session: _Session, shots: Path) -> None:
    """Both directions between two scenes in two towns: the frame API is asked for the
    chosen scene, the timeline takes its samples, and the map follows its own town."""
    session.wait_status("map drawn.")
    assert session.page.locator("#scene-id").inner_text() == SCENE_FULL
    full_ticks = session.ticks()
    assert session.slider("aria-valuemax") == 6  # the cooperative fixture's seven pose times

    session.requests.clear()
    session.choose_scene(SCENE_BARE)
    session.wait_status("no map for Town06.")
    assert f"/api/scenes/{SCENE_BARE}" in session.requests
    assert f"/api/scenes/{SCENE_BARE}/frame?time_us=0" in session.requests
    assert any(request.startswith(f"/api/scenes/{SCENE_BARE}/map") for request in session.requests)
    assert session.page.locator("#scene-id").inner_text() == SCENE_BARE
    assert session.slider("aria-valuemax") == BARE_SAMPLES - 1
    assert session.slider("aria-valuenow") == 0
    bare_ticks = session.ticks()
    assert bare_ticks != full_ticks
    assert bare_ticks[-1] == "2.9 s"
    assert "Town06" in session.page.locator(".crumb-dataset").inner_text()
    session.page.screenshot(path=str(shots / "scene-switch.png"))

    session.requests.clear()
    session.choose_scene(SCENE_FULL)
    session.wait_status("map drawn.")
    assert f"/api/scenes/{SCENE_FULL}/frame?time_us=0" in session.requests
    assert f"/api/scenes/{SCENE_FULL}/map/lines" in session.requests
    assert session.slider("aria-valuemax") == 6
    assert session.ticks() == full_ticks


def test_predictions_block_lists_the_run_and_counts_its_matches(
    session: _Session, shots: Path
) -> None:
    """With a predictions root the block names the evaluated run, the status chips carry
    this sample's counts once the match rows are drawn, and the timeline grows the two
    evaluation sparklines."""
    assert session.page.locator("summary", has_text="Predictions").count() == 1
    run = session.page.locator("#prediction-run")
    session.wait_for(lambda: run.count() == 1 and run.inner_text() == "synthetic", "the run menu")
    chips = session.page.locator("[aria-label=Statuses] .chip .num")
    session.wait_for(lambda: chips.count() >= 3, "status chips with counts")
    counts = [int(chips.nth(i).inner_text()) for i in range(chips.count())]
    assert sum(counts) > 0, counts
    assert session.page.locator(".legend", has_text="TP").count() == 1
    assert session.page.locator(".spark-eval").count() == 2
    card = (
        session.page.locator(".eval-head").first.inner_text()
        + session.page.locator(".eval-grid").first.inner_text()
    )
    assert "map@0.5" in card.lower(), card  # CSS uppercases the labels
    assert session.missing() == []
    session.page.screenshot(path=str(shots / "predictions.png"))


def test_each_pane_says_what_is_missing(session: _Session, shots: Path) -> None:
    """A scene without lidar, image files, map or predictions names each gap in the
    viewport pill, the layers pane and the camera panel, and asks for no image files."""
    session.requests.clear()
    session.choose_scene(SCENE_BARE)
    session.wait_for(lambda: len(session.missing()) >= 4, "the missing-data pill")
    assert session.missing() == [
        "Points: no lidar staged.",
        "Camera: no camera images staged.",
        "Map: no map for Town06.",
        "Predictions: no prediction runs for this scene.",
    ]
    layer_notes = session.page.locator(".panel .empty-state")
    assert [layer_notes.nth(i).inner_text() for i in range(layer_notes.count())] == [
        "Points: no lidar staged.",
        "Map: no map for Town06.",
    ]
    assert (
        session.page.locator(".cam-strip-note").inner_text() == "No image: no camera images staged."
    )
    assert session.page.locator(".cam-thumb canvas").count() == 0
    assert (
        "no prediction runs for this scene."
        in session.page.locator("details", has_text="Predictions").inner_text()
    )
    assert session.status().endswith("no map for Town06.")
    assert not [url for url in session.requests if "/image?" in url], session.requests
    session.page.screenshot(path=str(shots / "empty-states.png"))


def test_scene_list_shows_every_scene_without_scrolling(session: _Session) -> None:
    """Eleven scenes: the last option sits inside the open list's box and is clickable.
    (A 240 px list showed eight rows and hid the rest behind an overlay scrollbar.)"""
    session.page.locator("#scene-id").click()
    options = session.page.locator("[role=option]")
    assert options.count() == 2 + len(FILLER_SCENES)
    last = options.nth(options.count() - 1)
    assert last.inner_text() == FILLER_SCENES[-1]
    list_box = session.page.locator(".menu-list").bounding_box()
    last_box = last.bounding_box()
    assert list_box is not None and last_box is not None
    assert last_box["y"] + last_box["height"] <= list_box["y"] + list_box["height"] + 1
    last.click()
    session.wait_status(FILLER_SCENES[-1])
    assert session.page.locator("#scene-id").inner_text() == FILLER_SCENES[-1]


def _image_requests(session: _Session, time_us: int) -> list[str]:
    return [
        url.split("sensor_id=")[-1].split("&")[0]
        for url in session.requests
        if "/image?" in url and f"time_us={time_us}&" in url
    ]


def _at_sample(session: _Session, label: str) -> None:
    session.wait_for(lambda: label in session.page.locator(".clock").inner_text(), label)


def _stored_view(session: _Session) -> dict[str, object]:
    """The page's `coperceive-view` settings."""
    raw: object = session.page.evaluate("() => JSON.parse(localStorage.getItem('coperceive-view'))")
    assert isinstance(raw, dict)
    rows = cast(dict[object, object], raw)
    return {str(key): value for key, value in rows.items()}


def _strip_open(session: _Session) -> bool:
    return session.page.locator(".cam-strip").get_attribute("data-open") == "true"


def test_camera_strip_fetches_visible_thumbnails_once_and_nothing_when_collapsed(
    session: _Session,
) -> None:
    """Open strip at the sample with two camera files: one thumbnail request per camera;
    opening the split pane asks for that camera at the split width (a second, larger thumbnail).
    Collapsed (C), the next sample with files is not requested; opening the strip again fetches
    it."""
    step = session.page.locator("button[aria-label='Step forward']")
    step.click()
    step.click()
    _at_sample(session, "sample 3 / 7")
    session.wait_for(
        lambda: sorted(_image_requests(session, 100000)) == ["cam_front", "cam_rear"],
        "both thumbnails",
    )
    session.wait_for(lambda: session.page.locator(".cam-thumb canvas").count() == 2, "thumbnails")
    session.page.locator(".cam-thumb[data-camera='vehicle/cam_front']").click()
    session.wait_for(lambda: session.page.locator(".camera-split canvas").count() == 1, "split")
    # The split pane asks for the same camera at its display width; the strip itself did not
    # refetch either thumbnail (no duplicate 160 px requests).
    assert sorted(_image_requests(session, 100000)) == ["cam_front", "cam_front", "cam_rear"]
    session.page.keyboard.press("Escape")
    session.page.keyboard.press("c")
    session.wait_for(lambda: not _strip_open(session), "collapsed")
    step.click()
    step.click()
    _at_sample(session, "sample 5 / 7")
    session.page.wait_for_timeout(600)
    assert _image_requests(session, 200000) == []
    session.page.keyboard.press("c")
    session.wait_for(
        lambda: sorted(_image_requests(session, 200000)) == ["cam_front", "cam_rear"],
        "thumbnails after reopening",
    )


def _hit_targets(session: _Session) -> dict[str, str]:
    """What elementFromPoint finds at the 3D canvas centre and its four corners, 14 px in
    (the viewport's 12 px rounded corners clip the canvas itself). The non-interactive
    HUD pills are pointer-transparent; the viewpoint switch at the top right is not."""
    found: object = session.page.evaluate(
        """() => {
          const canvas = document.querySelector('.viewer-canvas');
          const b = canvas.getBoundingClientRect();
          const pts = {
            centre: [b.left + b.width / 2, b.top + b.height / 2],
            top_left: [b.left + 14, b.top + 14],
            top_right: [b.right - 14, b.top + 14],
            bottom_left: [b.left + 14, b.bottom - 14],
            bottom_right: [b.right - 14, b.bottom - 14],
          };
          const out = {};
          for (const [name, [x, y]] of Object.entries(pts)) {
            const el = document.elementFromPoint(x, y);
            const pill = el && el.closest('.view-pill');
            out[name] = el === canvas ? 'canvas' : pill ? 'view-pill' : el ? el.tagName : 'none';
          }
          return out;
        }"""
    )
    assert isinstance(found, dict)
    rows = cast(dict[object, object], found)
    return {str(key): str(value) for key, value in rows.items()}


def _assert_canvas_uncovered(session: _Session) -> None:
    hits = _hit_targets(session)
    expected = {
        "centre": "canvas",
        "top_left": "canvas",
        "bottom_left": "canvas",
        "bottom_right": "canvas",
    }
    assert {k: hits[k] for k in expected} == expected, hits
    assert hits["top_right"] in {"canvas", "view-pill"}, hits  # the viewpoint switch lives there


def test_the_3d_canvas_is_never_covered_and_keeps_its_height(
    session: _Session, shots: Path
) -> None:
    """With the strip open, collapsed and in the split view, the canvas centre and corners
    hit the canvas itself, and the split view takes width, not height, from the 3D view."""
    canvas = session.page.locator(".viewer-canvas")
    before = canvas.bounding_box()
    assert before is not None
    _assert_canvas_uncovered(session)
    session.page.keyboard.press("c")
    session.wait_for(lambda: not _strip_open(session), "collapsed")
    _assert_canvas_uncovered(session)
    session.page.screenshot(path=str(shots / "strip-collapsed.png"))
    session.page.keyboard.press("c")
    session.wait_for(lambda: session.page.locator(".cam-thumb").count() == 2, "thumbnails")
    session.page.locator(".cam-thumb[data-camera='vehicle/cam_rear']").click()
    session.wait_for(lambda: session.page.locator(".camera-split").count() == 1, "the split view")
    split = canvas.bounding_box()
    assert split is not None
    assert split["height"] == pytest.approx(before["height"], abs=1)
    assert split["width"] < before["width"] * 0.85
    _assert_canvas_uncovered(session)
    assert session.page.locator(".split-divider").count() == 1
    session.page.screenshot(path=str(shots / "split-view.png"))


def test_c_toggles_the_strip_and_a_thumbnail_opens_and_closes_the_split(
    session: _Session,
) -> None:
    assert _strip_open(session)
    assert session.page.locator(".cam-group").count() == 1  # one agent with cameras here
    session.page.keyboard.press("C")
    assert not _strip_open(session)
    assert session.page.locator(".cam-thumb").count() == 0
    session.page.keyboard.press("C")
    assert _strip_open(session)
    thumb = session.page.locator(".cam-thumb[data-camera='vehicle/cam_front']")
    thumb.click()
    session.wait_for(lambda: session.page.locator(".camera-split").count() == 1, "the split view")
    assert thumb.get_attribute("aria-pressed") == "true"
    toggles = session.page.locator(".camera-split .pip-toggle")
    assert [toggles.nth(i).get_attribute("aria-pressed") for i in range(toggles.count())] == [
        "true",
        "true",
    ]
    thumb.click()  # the same click closes it
    session.wait_for(lambda: session.page.locator(".camera-split").count() == 0, "closed")
    thumb.click()
    session.wait_for(lambda: session.page.locator(".camera-split").count() == 1, "split again")
    stored = _stored_view(session)
    assert stored.get("splitCamera") == "vehicle/cam_front"
    assert stored.get("stripOpen") is True
    session.page.keyboard.press("Escape")
    session.wait_for(lambda: session.page.locator(".camera-split").count() == 0, "closed by Esc")
    stored = _stored_view(session)
    assert stored.get("splitCamera") is None
    assert session.page.locator(".pip").count() == 0  # the floating panel is gone


REPEAT = int(os.environ.get("COPERCEIVE_E2E_REPEAT", "1"))  # the gates job can run a test N times


@pytest.mark.parametrize("_repeat", range(REPEAT))
def test_choosing_a_scene_while_playing_pauses_at_once(session: _Session, _repeat: int) -> None:
    """The old scene stops prefetching when another scene is chosen, so the chosen
    scene's summary is not queued behind it. Every wait is on a state or an event, not
    on wall time: playing with a sample advanced, the option present, paused, the new
    status, network idle. Adarsh's bound: at most 10 old-scene requests after the choice."""
    page = session.page
    session.choose_scene(SCENE_BARE)
    page.locator("button[aria-label=Play]").click()
    session.wait_for(lambda: page.locator("button[aria-label=Pause]").count() == 1, "playing")
    session.wait_for(lambda: session.slider("aria-valuenow") >= 1, "a sample advanced")
    page.locator("#scene-id").click()
    option = page.locator("[role=option]", has_text=SCENE_FULL)
    session.wait_for(lambda: option.count() == 1, "the scene option")
    # The click itself is the choice. Requests that were already in flight when it was
    # dispatched are not "after the choice": the old scene's prefetch may legitimately have
    # queued one window of them just before the event. Measure from after the click
    # returns, not from a snapshot taken before it; the waits below are the #49 rule
    # (state or event, never wall time).
    option.click()
    after_click = len(session.requests)
    session.wait_for(lambda: page.locator("button[aria-label=Play]").count() == 1, "paused")
    session.wait_status(SCENE_FULL)
    old_scene_after_click = [
        url for url in session.requests[after_click:] if f"/api/scenes/{SCENE_BARE}/" in url
    ]
    assert len(old_scene_after_click) <= 10, old_scene_after_click
    page.wait_for_load_state("networkidle")
    settled = [url for url in session.requests[after_click:] if f"/api/scenes/{SCENE_BARE}/" in url]
    assert settled == old_scene_after_click, settled[len(old_scene_after_click) :]
    assert session.slider("aria-valuenow") == 0


@pytest.fixture(scope="module")
def browser_without_webgl(playwright: Playwright) -> Iterator[Browser]:
    """Chromium with WebGL switched off, the situation of a blocked GPU or a remote desktop.
    Launched from the module's Playwright, next to the ordinary browser."""
    launched = _launch(playwright, ["--disable-webgl", "--disable-webgl2", "--disable-3d-apis"])
    yield launched
    launched.close()


def _assert_non_webgl_viewer_works(page: Page) -> None:
    notice = page.locator(".webgl-missing")
    deadline = time.monotonic() + 10
    while notice.count() == 0 and time.monotonic() < deadline:
        page.wait_for_timeout(100)
    assert notice.count() == 1, "no WebGL notice"
    notice_text = notice.inner_text()
    assert (
        "3D view unavailable: this computer's graphics (WebGL) could not start. "
        "Camera images, boxes and scores still work."
    ) in notice_text, notice_text
    copy_btn = notice.locator('[data-testid="copy-webgl-diagnostics"]')
    assert copy_btn.count() == 1, "missing Copy diagnostics button"
    assert "Copy diagnostics" in copy_btn.inner_text()

    # Camera strip starts collapsed by default in browser mode; open it so
    # thumbnails mount and draw their 2D canvases without WebGL.
    toggle = page.locator(".cam-strip[data-open='false'] .cam-strip-toggle")
    if toggle.count() > 0:
        toggle.click()

    # Step forward to sample 3 / 7 (where Town03-000 stages camera PNGs) so we also
    # verify stepping advances frames cleanly without WebGL.
    step = page.locator("button[aria-label='Step forward']")
    step.click()
    step.click()
    deadline = time.monotonic() + 10
    while "sample 3 / 7" not in page.locator(".clock").inner_text() and time.monotonic() < deadline:
        page.wait_for_timeout(100)
    clock_text = page.locator(".clock").inner_text()
    assert "sample 3 / 7" in clock_text, clock_text

    # Non-3D features keep working without WebGL: camera thumbnails, boxes, and evaluation scores.
    ready: dict[str, int | bool] = {}
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        ready = cast(
            dict[str, int | bool],
            page.evaluate(
                """() => {
                    const camSel = "section.cam-strip[data-open='true'] .cam-thumb canvas";
                    const cams = [...document.querySelectorAll(camSel)]
                        .filter(c => c.width > 0 && c.height > 0).length;
                    const boxSel = 'button.eye[aria-label="Boxes"] .eye-meta';
                    const boxesText = (document.querySelector(boxSel)?.textContent || "0").trim();
                    const boxes = parseInt(boxesText, 10) || 0;
                    const evalText = (document.querySelector(".eval-head")?.textContent || "")
                        + (document.querySelector(".eval-grid")?.textContent || "");
                    const chipSel = "[aria-label=Statuses] .chip .num";
                    const chipNodes = [...document.querySelectorAll(chipSel)];
                    const chips = chipNodes.reduce(
                        (s, el) => s + (parseInt((el.textContent || "0").trim(), 10) || 0),
                        0,
                    );
                    const hasMap = evalText.toLowerCase().includes("map@0.5");
                    return { cams, boxes, hasMap, chips };
                }"""
            ),
        )
        if (
            int(ready["cams"]) >= 1
            and int(ready["boxes"]) > 0
            and bool(ready["hasMap"])
            and int(ready["chips"]) > 0
        ):
            break
        page.wait_for_timeout(100)
    else:
        pytest.fail(f"Non-WebGL viewer panels did not populate: {ready}")

    assert page.locator("#scene-id").inner_text() == SCENE_FULL
    assert page.locator("button[aria-label=Play]").count() == 1
    assert "sample 3 / 7" in page.locator(".clock").inner_text()


def test_a_browser_without_webgl_gets_a_message_not_a_blank_page(
    browser_without_webgl: Browser, viewer_url: str
) -> None:
    page = browser_without_webgl.new_page(viewport={"width": 1400, "height": 900})
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(f"{viewer_url}/#/viewer", wait_until="networkidle")
    _assert_non_webgl_viewer_works(page)
    assert errors == [], errors
    page.close()


def test_broken_webgl_precision_format_shows_diagnostics_and_loads_cameras_and_scores(
    browser: Browser, viewer_url: str
) -> None:
    """Simulates a broken VM WebGL driver (like macos-15-intel WKWebView) where
    getContext('webgl2') returns an object whose getShaderPrecisionFormat/VENDOR/RENDERER
    return null so THREE.WebGLRenderer throws."""
    context = browser.new_context(
        viewport={"width": 1400, "height": 900},
        permissions=["clipboard-read", "clipboard-write"],
    )
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.add_init_script(
        """(() => {
            const origGetContext = HTMLCanvasElement.prototype.getContext;
            HTMLCanvasElement.prototype.getContext = function(type, ...args) {
                const ctx = origGetContext.call(this, type, ...args);
                if (type === "webgl" || type === "webgl2" || type === "experimental-webgl") {
                    if (!ctx) {
                        return null;
                    }
                    return new Proxy(ctx, {
                        get(target, prop) {
                            if (prop === "getShaderPrecisionFormat") {
                                return () => null;
                            }
                            if (prop === "getParameter") {
                                return (pname) => {
                                    if (pname === target.VENDOR || pname === target.RENDERER) {
                                        return null;
                                    }
                                    return target.getParameter(pname);
                                };
                            }
                            if (prop === "getExtension") {
                                return (name) => {
                                    if (name === "WEBGL_debug_renderer_info") {
                                        return null;
                                    }
                                    return target.getExtension(name);
                                };
                            }
                            const value = target[prop];
                            return typeof value === "function" ? value.bind(target) : value;
                        },
                    });
                }
                return ctx;
            };
        })();"""
    )
    page.goto(f"{viewer_url}/#/viewer", wait_until="networkidle")
    _assert_non_webgl_viewer_works(page)
    notice_text = page.locator(".webgl-missing").inner_text()
    assert "Graphics readout: vendor null" in notice_text, notice_text
    assert "renderer null" in notice_text, notice_text

    copy_btn = page.locator('[data-testid="copy-webgl-diagnostics"]')
    copy_btn.click()
    deadline = time.monotonic() + 5
    while "Copied diagnostics" not in copy_btn.inner_text() and time.monotonic() < deadline:
        page.wait_for_timeout(50)
    copied = page.evaluate("() => navigator.clipboard.readText()")
    assert "vendor: null" in copied, copied
    assert "renderer: null" in copied, copied
    assert "vertexHighFloatPrecision: null" in copied, copied
    assert "/Users/" not in copied and "/home/" not in copied and "127.0.0.1" not in copied, copied
    assert errors == [], errors
    context.close()


def test_agent_display_names_label_the_panels_and_raw_ids_stay_in_tooltips(
    session: _Session,
) -> None:
    """A scene with display names shows them in the agent list, the telemetry cards, the
    camera strip and the split view, with the raw agent id as the hover text; a scene
    without names shows the raw id."""
    page = session.page
    expected = [(agent.display_name, agent.agent_id) for agent in _full_scene().agents]
    assert [name for name, _ in expected] == ["Vehicle 1", "Drone 1", "RSU 1"]
    swatches = page.locator(".agent-list .swatch")
    listed = [
        (
            swatches.nth(i).locator("span").first.text_content(),
            swatches.nth(i).get_attribute("title"),
        )
        for i in range(swatches.count())
    ]
    assert listed == expected
    cards = page.locator(".tele header strong")
    shown = [
        (cards.nth(i).text_content(), cards.nth(i).get_attribute("title"))
        for i in range(cards.count())
    ]
    assert shown == expected
    if not _strip_open(session):
        page.keyboard.press("C")
    # The filmstrip (the default) names the agent on each thumbnail ...
    thumb = page.locator(".cam-thumb[data-camera='vehicle/cam_front']")
    session.wait_for(lambda: thumb.count() == 1, "the vehicle's camera thumbnail")
    assert thumb.locator(".cam-thumb-agent").text_content() == "Vehicle 1"
    assert thumb.get_attribute("title") == "Vehicle 1 cam_front (vehicle)"
    # ... and "One agent at a time" names the agent's group.
    page.locator(".cam-mode [role=radio]", has_text="Agent").click()
    group = page.locator(".cam-group-name[title='vehicle']")
    session.wait_for(lambda: group.count() == 1, "the vehicle's camera group")
    assert group.text_content() == "Vehicle 1"
    page.locator(".cam-mode [role=radio]", has_text="All").click()
    session.wait_for(lambda: page.locator(".cam-group-name").count() == 0, "the filmstrip")
    thumb.click()
    session.wait_for(lambda: page.locator(".camera-split").count() == 1, "the split view")
    bar = page.locator(".camera-split-bar strong span")
    assert bar.text_content() == "Vehicle 1" and bar.get_attribute("title") == "vehicle"
    assert page.locator(".camera-panel figcaption").text_content() == "cam_front · Vehicle 1"
    page.keyboard.press("Escape")
    session.choose_scene(SCENE_BARE)
    assert page.locator(".tele header strong").all_text_contents() == ["vehicle"]
    assert page.locator(".agent-list .swatch span").first.text_content() == "vehicle"


def test_legend_names_each_agent_of_the_scene(session: _Session) -> None:
    """The 3D legend names each agent with its own colour, in palette-slot order (type,
    then id): Vehicle 1, Drone 1, RSU 1 and Lane for the cooperative scene; the bare
    scene's one agent (no display name, so its id) and Lane for the single-vehicle scene."""

    # The status chips of an evaluated run follow "Lane"; the agents come first.
    def through_lane() -> list[str]:
        texts = [text.strip() for text in session.page.locator(".legend span").all_text_contents()]
        return texts[: texts.index("Lane") + 1]

    assert through_lane() == ["Vehicle 1", "Drone 1", "RSU 1", "Lane"]
    session.choose_scene(SCENE_BARE)
    assert through_lane() == ["vehicle", "Lane"]


def test_agent_visibility_toggles_remove_objects_from_scene_graph(session: _Session) -> None:
    """Toggling agent visibility removes points, frustums, and bounding boxes directly
    from the Three.js scene graph and updates object counts immediately."""
    session.open()
    session.wait_status(f"{SCENE_FULL} at", timeout_s=10.0)

    # Advance to sample 2 (100000 µs) where vehicle has points and both agents have boxes
    session.page.keyboard.press("ArrowRight")
    session.page.keyboard.press("ArrowRight")
    # The counts appear once that sample is drawn (points and boxes together).
    session.wait_status("at 100000 µs. 1 points", timeout_s=10.0)

    # Initial counts from Three.js scene graph
    initial = session.page.evaluate("() => window.__COPERCEIVE_SCENE_COUNTS__()")
    assert initial is not None
    assert initial["frustums"] == 2  # cam_front and cam_rear on vehicle
    assert initial["boxes"] == 6  # 3 vehicle boxes + 3 drone boxes
    assert initial["points"] == 1  # 1 point in vehicle lidar sweep
    assert initial["agents"] == 2  # vehicle and drone have poses at 100000 µs

    # Also verify direct stage reference if available in development mode
    has_stage = session.page.evaluate("() => typeof window.__COPERCEIVE_STAGE__ !== 'undefined'")
    if has_stage:
        stage_frustums = session.page.evaluate(
            "() => window.__COPERCEIVE_STAGE__.frustums.children.length"
        )
        assert stage_frustums == initial["frustums"]

    # 1. Hide Vehicle: vehicle's points and frustums must immediately disappear from scene graph
    vehicle_item = (
        session.page.locator(".agent-list li").filter(has_text="Vehicle 1").locator("button.swatch")
    )
    vehicle_item.click()

    after_vehicle = session.page.evaluate("() => window.__COPERCEIVE_SCENE_COUNTS__()")
    assert after_vehicle["points"] == 0, "LiDAR points must be removed when vehicle is hidden"
    assert after_vehicle["frustums"] == 0, "Camera frustums must be removed when vehicle is hidden"
    assert after_vehicle["boxes"] == 3, "Only drone's 3 boxes should remain"
    assert after_vehicle["agents"] == 1  # Only Drone 1 remains visible

    # 2. Hide Drone: drone's annotations/boxes and axis helper removed
    uav_item = (
        session.page.locator(".agent-list li").filter(has_text="Drone 1").locator("button.swatch")
    )
    uav_item.click()

    after_all = session.page.evaluate("() => window.__COPERCEIVE_SCENE_COUNTS__()")
    assert after_all["points"] == 0
    assert after_all["frustums"] == 0
    assert after_all["boxes"] == 0
    assert after_all["agents"] == 0

    # 3. Unhide Vehicle: vehicle's points, frustums, and boxes restored immediately
    vehicle_item.click()
    restored_veh = session.page.evaluate("() => window.__COPERCEIVE_SCENE_COUNTS__()")
    assert restored_veh["points"] == 1
    assert restored_veh["frustums"] == 2
    assert restored_veh["boxes"] == 3
    assert restored_veh["agents"] == 1

    # 4. Unhide Drone: all 6 boxes and 2 agents restored
    uav_item.click()
    restored_all = session.page.evaluate("() => window.__COPERCEIVE_SCENE_COUNTS__()")
    assert restored_all["points"] == 1
    assert restored_all["frustums"] == 2
    assert restored_all["boxes"] == 6
    assert restored_all["agents"] == 2


def test_playback_updates_status_line_every_frame(session: _Session) -> None:
    """The status line updates its sample time on every frame while playback is running."""
    session.open()
    session.wait_status(f"{SCENE_FULL} at 0 µs", timeout_s=10.0)

    # Ensure loop is active so playback does not immediately end after 400ms on short clip
    if session.page.locator("button[aria-label=Loop][aria-pressed=true]").count() == 0:
        session.page.keyboard.press("l")

    play = session.page.locator("button[aria-label=Play]")
    play.click()

    # Wait for the status line to advance beyond 0 µs while playback is running.
    # Capture the status line that satisfied the condition so a short 400ms looping
    # fixture does not wrap around to 0 µs before the post-wait assertion executes.
    advanced_status: str | None = None

    def _status_advanced() -> bool:
        nonlocal advanced_status
        if session.page.locator("button[aria-label=Pause]").count() != 1:
            return False
        st = session.status()
        if "at 0 µs" not in st and "µs." in st:
            advanced_status = st
            return True
        return False

    session.wait_for(
        _status_advanced,
        "status line to advance beyond 0 µs during active playback",
        timeout_s=5.0,
    )

    assert advanced_status is not None
    assert f"{SCENE_FULL} at " in advanced_status
    assert "at 0 µs" not in advanced_status

    # Pause playback so background loop does not consume CPU during subsequent tests
    pause = session.page.locator("button[aria-label=Pause]")
    if pause.count() == 1:
        pause.click()


def test_connect_screen_accessibility_and_navigation(session: _Session) -> None:
    """The Connect screen has no animated canvas backdrop and passes a11y across tabs."""
    session.page.goto(f"{session.base}/#/connect", wait_until="networkidle")
    assert session.page.locator("canvas").count() == 0, "Expected no canvas backdrop on Connect"

    # Accessibility audit with axe-core
    session.page.emulate_media(reduced_motion="no-preference")
    repo_root = Path(__file__).resolve().parents[1]
    axe_path = repo_root / "web" / "node_modules" / "axe-core" / "axe.min.js"
    if axe_path.exists():
        session.page.evaluate(axe_path.read_text(encoding="utf-8"))
        # Run axe on Connect / Library
        results = session.page.evaluate("""
            axe.run({
                runOnly: {
                    type: 'tag',
                    values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']
                }
            })
        """)
        violations = results.get("violations", [])
        serious = [v for v in violations if v.get("impact") in ("serious", "critical")]
        assert len(serious) == 0, f"Library tab axe violations: {serious}"

        # Run axe on Get Data
        session.page.click("button:has-text('Get Data')")
        results_gd = session.page.evaluate("""
            axe.run({
                runOnly: {
                    type: 'tag',
                    values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']
                }
            })
        """)
        violations_gd = results_gd.get("violations", [])
        serious_gd = [v for v in violations_gd if v.get("impact") in ("serious", "critical")]
        assert len(serious_gd) == 0, f"Get Data tab axe violations: {serious_gd}"

        # Run axe on Open Folder (Local Connect)
        session.page.click("button:has-text('Open Folder')")
        results_local = session.page.evaluate("""
            axe.run({
                runOnly: {
                    type: 'tag',
                    values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']
                }
            })
        """)
        violations_local = results_local.get("violations", [])
        serious_local = [v for v in violations_local if v.get("impact") in ("serious", "critical")]
        assert len(serious_local) == 0, f"Open Folder tab axe violations: {serious_local}"


def test_panel_states_empty_loading_error(session: _Session, shots: Path) -> None:
    """Verify empty, loading, and error states adhere to title, 1 sentence, and 1 button."""
    # 1. Empty state: In Viewer's Selected Object (Inspector) panel
    session.page.goto(f"{session.base}/#/viewer", wait_until="networkidle")
    empty_sel = ".side-card[aria-label='Selected object'] [data-testid='panel-state-empty']"
    empty_inspector = session.page.locator(empty_sel)
    empty_inspector.wait_for(state="visible", timeout=10000)
    title = (empty_inspector.locator(".panel-state-title").text_content() or "").strip()
    desc = (empty_inspector.locator(".panel-state-description").text_content() or "").strip()
    btn_count = empty_inspector.locator(".panel-state-action").count()
    assert btn_count == 0, "No dead action on empty inspector"

    assert title == "No object selected", f"Unexpected empty state title: {title}"
    assert desc.endswith("."), f"Description must be a sentence ending with period: {desc}"
    sentences = [s for s in desc.split(".") if s.strip()]
    assert len(sentences) == 1, f"Expected exactly 1 sentence, got: {desc}"
    assert "pip" not in (title + desc).lower(), "No CLI jargon permitted"

    # 2. Loading state: Dispatch test state to ConnectScreen in local tab
    session.page.goto(f"{session.base}/#/connect", wait_until="networkidle")
    session.page.evaluate("""() => {
        window.dispatchEvent(new CustomEvent('coperceive-test-panel-state', {
            detail: { tab: 'local', busy: true }
        }));
    }""")
    # Tabs stay mounted once shown; the Library's own loading state is in the
    # (hidden) Library panel. This is the one the Open Folder tab shows.
    loading_state = session.page.locator(
        ".tab-panel:not([hidden]) [data-testid='panel-state-loading']"
    )
    loading_state.wait_for(state="visible", timeout=5000)
    load_title = (loading_state.locator(".panel-state-title").text_content() or "").strip()
    load_desc = (loading_state.locator(".panel-state-description").text_content() or "").strip()
    load_action = (loading_state.locator(".panel-state-action").text_content() or "").strip()

    assert load_title == "Connecting to dataset", f"Unexpected loading title: {load_title}"
    assert load_desc.endswith("."), f"Loading description must be a sentence: {load_desc}"
    load_sentences = [s for s in load_desc.split(".") if s.strip()]
    assert len(load_sentences) == 1, f"Expected 1 sentence: {load_desc}"
    assert load_action == "Cancel", f"Unexpected loading action button: {load_action}"
    jargon_free = (load_title + load_desc + load_action).lower()
    assert "coperceive" not in jargon_free, "No CLI jargon permitted"

    # 3. Error state: Dispatch error state to ConnectScreen
    err_detail = "Unable to start the local service with the chosen folder."
    session.page.evaluate(f"""() => {{
        window.dispatchEvent(new CustomEvent('coperceive-test-panel-state', {{
            detail: {{ busy: false, error: '{err_detail}' }}
        }}));
    }}""")
    # The (hidden, still mounted) Get Data tab has its own catalog error.
    error_state = session.page.locator("[data-testid='panel-state-error']:visible")
    error_state.wait_for(state="visible", timeout=5000)
    err_title = (error_state.locator(".panel-state-title").text_content() or "").strip()
    err_desc = (error_state.locator(".panel-state-description").text_content() or "").strip()
    err_action = (error_state.locator(".panel-state-action").text_content() or "").strip()

    assert err_title == "Connection failed", f"Unexpected error title: {err_title}"
    assert err_desc.endswith("."), f"Error description must be a sentence: {err_desc}"
    err_sentences = [s for s in err_desc.split(".") if s.strip()]
    assert len(err_sentences) == 1, f"Expected 1 sentence: {err_desc}"
    assert err_action == "Choose Another Folder", f"Unexpected error action button: {err_action}"
    assert "bash" not in (err_title + err_desc + err_action).lower(), "No CLI jargon permitted"

    session.page.screenshot(path=str(shots / "panel-states.png"))


def test_system_theme_follows_prefers_color_scheme(session: _Session) -> None:
    """Default theme follows system appearance (prefers-color-scheme)."""
    # 1. Dark scheme
    session.page.emulate_media(color_scheme="dark")
    session.page.reload(wait_until="networkidle")
    info = session.page.evaluate("""() => ({
        matches: window.matchMedia('(prefers-color-scheme: dark)').matches,
        theme: document.documentElement.dataset.theme,
        override: localStorage.getItem('coperceive-theme-override'),
        view: localStorage.getItem('coperceive-view')
    })""")
    assert info["theme"] == "dark", f"Expected dark theme under dark scheme, got: {info}"

    # 2. Light scheme
    session.page.emulate_media(color_scheme="light")
    session.page.reload(wait_until="networkidle")
    theme_light = session.page.evaluate("() => document.documentElement.dataset.theme")
    assert theme_light == "light", f"Expected light theme under light scheme, got: {theme_light}"

    # 3. User override locks theme
    session.page.click("button[aria-label='Use dark theme']")
    theme_override = session.page.evaluate("() => document.documentElement.dataset.theme")
    assert theme_override == "dark", f"Expected dark theme after override, got: {theme_override}"


def test_keyboard_navigation_flow(session: _Session) -> None:
    """Keyboard-only path: Connect -> Library -> open scene -> play with visible focus."""
    session.page.goto(f"{session.base}/#/connect", wait_until="networkidle")

    # Focus and activate Library tab via keyboard
    library_tab = session.page.locator("button[role='tab']:has-text('Library')")
    library_tab.focus()
    session.page.keyboard.press("Enter")

    # Tab to the open button for a scene
    open_btn = session.page.locator("button[aria-label^='Open scene']").first
    open_btn.wait_for(state="visible", timeout=10000)
    open_btn.focus()
    session.page.keyboard.press("Enter")

    # Wait for viewer to load or navigate
    session.page.wait_for_selector(".timeline-tools", timeout=10000)
    play_btn = session.page.locator("button[aria-label='Play'], button[aria-label='Pause']").first
    play_btn.wait_for(state="visible", timeout=10000)

    # Press Space or click Play button via keyboard
    session.page.keyboard.press("Space")
    time.sleep(0.3)
    play_state = session.page.evaluate("""() => {
        return window.__COPERCEIVE_PLAYBACK_STATE__ ? window.__COPERCEIVE_PLAYBACK_STATE__() : null;
    }""")
    assert play_state is not None, "Playback state must be available"


def test_export_dialog_native_flow(session: _Session, tmp_path: Path) -> None:
    """Export dialog opens, saves still via native save dialog in desktop mode,
    and surfaces 'Show in Finder'.
    """
    dest_file = tmp_path / "saved_still.png"
    session.page.add_init_script(
        f"""
        window.__COPERCEIVE_DESKTOP__ = true;
        window.__TAURI_INTERNALS__ = {{
            invocations: [],
            pickedPath: {json.dumps(str(dest_file))},
            transformCallback: function(cb) {{ return 0; }},
            invoke: async function(cmd, args) {{
                this.invocations.push({{ cmd, args }});
                if (cmd === 'pick_save_path') {{
                    return this.pickedPath;
                }}
                if (cmd === 'save_exported_file') {{
                    return this.pickedPath;
                }}
                if (cmd === 'reveal_in_finder') {{
                    return null;
                }}
                return null;
            }}
        }};
        """
    )
    session.page.reload(wait_until="networkidle")
    session.wait_status(SCENE_FULL)
    session.page.wait_for_selector(".top-actions button:has-text('Export')", timeout=5000)

    # Open Export dialog
    session.page.click(".top-actions button:has-text('Export')")
    session.page.wait_for_selector("div[role='dialog'] h2:has-text('Export')", timeout=5000)

    # Click 'Save still'
    session.page.click("div[role='dialog'] button:has-text('Save still')")

    # Verify status updates and reveal button appears
    # (Finder on macOS, folder on Linux, Explorer on Windows)
    reveal_sel = (
        "button:has-text('Show in Finder'), "
        "button:has-text('Show in folder'), "
        "button:has-text('Show in Explorer')"
    )
    session.page.wait_for_selector(reveal_sel, timeout=10000)
    note_locator = session.page.locator("div[role='dialog'] p.muted:not(#export-detail)")
    note_text = note_locator.text_content() or ""
    assert "saved_still.png" in note_text
    assert "Saved to" in note_text

    # Click reveal button and verify IPC was invoked
    session.page.click(reveal_sel)
    session.page.wait_for_function(
        "() => window.__TAURI_INTERNALS__.invocations.some(i => i.cmd === 'reveal_in_finder')"
    )
    invocations = session.page.evaluate("window.__TAURI_INTERNALS__.invocations")
    cmds = [inv["cmd"] for inv in invocations]
    assert "pick_save_path" in cmds
    assert "save_exported_file" in cmds
    assert "reveal_in_finder" in cmds


def test_export_dialog_colours_agents_as_the_viewer_does_unless_type_is_chosen(
    session: _Session,
) -> None:
    """Colour agents by starts on Agent, the viewer's mode. The figure and paper requests
    carry the choice, and it can be changed from the keyboard."""
    page = session.page
    page.click(".top-actions button:has-text('Export')")
    page.wait_for_selector("div[role='dialog'] h2:has-text('Export')", timeout=5000)

    def shown(selector: str) -> str:
        # The text in the document; labels are upper-cased by a style, not in the markup.
        return (page.locator(selector).text_content() or "").strip()

    assert shown("#plot-colour-by-label") == "Colour agents by"
    assert shown("#plot-colour-by") == "Agent"
    # The paper panel offers the choice only with the frames it applies to.
    assert page.locator("#paper-colour-by").count() == 0
    assert "Colour agents by applies" not in shown(".paper-export .paper-note")
    page.check("#paper-qualitative")
    session.wait_for(lambda: page.locator("#paper-colour-by").count() == 1, "the paper menu")
    assert shown("#paper-colour-by-label") == "Colour agents by"
    assert shown("#paper-colour-by") == "Agent"
    assert "Colour agents by applies to the qualitative frames." in shown(
        ".paper-export .paper-note"
    )
    note = shown("#plot-colour-note")
    assert "Agent gives each agent the colour it has in this view" in note
    assert "Type gives each agent the colour of its type" in note
    assert "Seen by" not in note

    def sent_by(button: str, route: str) -> dict[str, object]:
        with page.expect_request(
            lambda request: request.method == "POST" and request.url.endswith(route)
        ) as sent:
            page.click(button)
        response = sent.value.response()
        assert response is not None and response.ok, route
        return cast(dict[str, object], sent.value.post_data_json)

    bev = "div[role='dialog'] button:has-text(\"Bird's-eye\")"
    first = sent_by(bev, "/export/bev")
    assert (first["agent_colors"], first["color_by"]) == ("agent", "agent")
    session.wait_for(lambda: page.locator(bev).is_enabled(), "the first figure to finish")

    # Keyboard only: open the menu, move to Type, choose it.
    page.focus("#plot-colour-by")
    page.keyboard.press("Enter")
    page.keyboard.press("Tab")
    page.keyboard.press("Tab")
    page.keyboard.press("Enter")
    session.wait_for(lambda: shown("#plot-colour-by") == "Type", "Type to be chosen")
    second = sent_by(bev, "/export/bev")
    assert (second["agent_colors"], second["color_by"]) == ("type", "agent")
    session.wait_for(lambda: page.locator(bev).is_enabled(), "the second figure to finish")

    # The paper panel has its own choice, still on the viewer's mode.
    paper = sent_by("#export-paper", "/export/paper")
    assert (paper["agent_colors"], paper["qualitative"]) == ("agent", True)


@pytest.fixture
def seen_by_viewer_url(tmp_path: Path) -> Iterator[str]:
    """The usual roots, with the full scene marked as ingested by an adapter whose boxes
    record who observed them, so the viewer offers "Seen by". Its own server, so the
    module's scenes stay as the other tests expect them."""
    bundle = _bundle_dir()
    if bundle is None:
        _unavailable("no web bundle: set COPERCEIVE_WEB_DIST to a vite build directory")
    scenes, maps, predictions = _write_roots(tmp_path)
    marker = scenes / SCENE_FULL / "COMPLETE.json"
    marker.write_text(json.dumps({"adapter": "griffin"}) + "\n", encoding="utf-8")
    app = create_app(root=scenes, token=None, maps=maps, predictions=predictions, static=bundle)
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, name="viewer-seen-by-e2e", daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started, "uvicorn did not start"
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)


def test_export_dialog_draws_a_figure_while_the_viewer_colours_by_seen_by(
    browser: Browser, seen_by_viewer_url: str
) -> None:
    """A figure has no Seen by colours. With that choice on, the dialog says boxes take
    their agent's colour, and the bird's-eye request is sent that way and answered."""
    page = browser.new_page(viewport={"width": 1400, "height": 900})
    session = _Session(page, seen_by_viewer_url)
    try:
        session.open()
        seen = page.locator("[role=group][aria-label='Colour by'] button", has_text="Seen by")
        session.wait_for(lambda: seen.count() == 1, "the Seen by choice")
        seen.click()
        session.wait_for(lambda: seen.get_attribute("aria-pressed") == "true", "Seen by chosen")
        page.click(".top-actions button:has-text('Export')")
        page.wait_for_selector("div[role='dialog'] h2:has-text('Export')", timeout=5000)
        note = (page.locator("#plot-colour-note").text_content() or "").strip()
        assert "Agent gives each agent the colour it has in this view" in note
        assert (
            "Figures cannot show Seen by colours, so their boxes take the agent's colour." in note
        )
        with page.expect_request(
            lambda request: request.method == "POST" and request.url.endswith("/export/bev")
        ) as sent:
            page.click("div[role='dialog'] button:has-text(\"Bird's-eye\")")
        response = sent.value.response()
        assert response is not None and response.status == 200
        body = cast(dict[str, object], sent.value.post_data_json)
        assert (body["color_by"], body["agent_colors"]) == ("agent", "agent")
        assert session.errors == [], session.errors
    finally:
        page.close()


def test_identifier_inputs_have_autocapitalize_and_autocorrect_disabled(
    session: _Session,
) -> None:
    """Identifier, host, user, path and partition inputs disable auto-capitalisation."""
    session.page.goto(f"{session.base}/#/connect", wait_until="networkidle")

    # 1. Connect screen storage path input (under Open Folder tab)
    session.page.click("button:has-text('Open Folder')")
    data_root = session.page.locator("input[aria-label='Selected dataset folder']")
    assert data_root.count() == 1
    assert data_root.get_attribute("autocapitalize") == "off"
    assert data_root.get_attribute("autocorrect") == "off"
    assert data_root.get_attribute("spellcheck") == "false"
    assert data_root.get_attribute("autocomplete") == "off"

    # 2. HPC Workspace Add server inputs
    session.page.click("button:has-text('HPC Workspace')")
    add_btn = session.page.locator("button:has-text('Add server')").first
    add_btn.click()

    expected_ids = [
        "hpc-name",
        "hpc-host",
        "hpc-user",
        "hpc-data-root",
        "hpc-scratch",
        "hpc-results-root",
        "hpc-code-roots",
        "hpc-partition",
        "hpc-time",
        "hpc-cpus",
        "hpc-mem",
        "hpc-interpreter",
        "hpc-wheelhouse",
    ]
    for field_id in expected_ids:
        inp = session.page.locator(f"#{field_id}")
        assert inp.count() == 1, f"Missing #{field_id}"
        assert inp.get_attribute("autocapitalize") == "off", f"{field_id} autocapitalize"
        assert inp.get_attribute("autocorrect") == "off", f"{field_id} autocorrect"
        assert inp.get_attribute("spellcheck") == "false", f"{field_id} spellcheck"
        assert inp.get_attribute("autocomplete") == "off", f"{field_id} autocomplete"

    # Conditional environment inputs
    session.page.select_option("#hpc-env-kind", "modules")
    modules_inp = session.page.locator("#hpc-modules")
    assert modules_inp.count() == 1
    assert modules_inp.get_attribute("autocapitalize") == "off"
    assert modules_inp.get_attribute("autocorrect") == "off"
    assert modules_inp.get_attribute("spellcheck") == "false"
    assert modules_inp.get_attribute("autocomplete") == "off"

    session.page.select_option("#hpc-env-kind", "container")
    img_inp = session.page.locator("#hpc-image")
    assert img_inp.count() == 1
    assert img_inp.get_attribute("autocapitalize") == "off"
    assert img_inp.get_attribute("autocorrect") == "off"
    assert img_inp.get_attribute("spellcheck") == "false"
    assert img_inp.get_attribute("autocomplete") == "off"

    # 3. Typing lowercase values retains them without transformation
    user_input = session.page.locator("#hpc-user")
    user_input.fill("")
    user_input.press_sequentially("alicelowercase")
    assert user_input.input_value() == "alicelowercase"

    session.page.select_option("#hpc-scheduler", "slurm")
    partition_input = session.page.locator("#hpc-partition")
    partition_input.fill("")
    partition_input.press_sequentially("ps")
    assert partition_input.input_value() == "ps"


def test_updater_quiet_on_404_launch_and_shows_uptodate_on_manual_check(
    browser: Browser,
    viewer_url: str,
) -> None:
    """A 404 on latest.json is quiet on launch (no error toast, no banner), but
    shows 'You're up to date' on a manual check."""
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class _H(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(404)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            return

    server = HTTPServer(("127.0.0.1", 0), _H)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    page.add_init_script(
        f"""
        window.__COPERCEIVE_DESKTOP__ = true;
        window.__COPERCEIVE_TEST_ENV__ = true;
        window.__COPERCEIVE_UPDATE_URL__ = "http://127.0.0.1:{port}/latest.json";
        """
    )
    session = _Session(page, viewer_url)

    try:
        session.open()
        session.wait_status(SCENE_FULL)

        # On launch, wait 1.5s for initial background check to finish
        time.sleep(1.5)
        # Verify no error toast and no update banner
        body_text = session.page.locator("body").inner_text() or ""
        assert "Could not check for updates" not in body_text
        assert "is ready" not in body_text

        # Trigger manual check
        session.page.evaluate("() => window.__COPERCEIVE_CHECK_UPDATES__(true)")
        session.page.wait_for_selector(".update-status", timeout=5000)
        status_text = session.page.locator(".update-status").inner_text() or ""
        assert "You're up to date" in status_text
    finally:
        context.close()
        server.shutdown()


def test_updater_bad_signature_is_rejected_with_error(
    browser: Browser,
    viewer_url: str,
) -> None:
    """A manifest with a bad signature is rejected with an error on install and
    never marked installed."""
    import base64
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    raw_minisign = (
        "untrusted comment: signature from minisign secret key\n"
        "RUTX5qZvdPSepPF2zsjvP/L/TQtBLRnWRvaq+4omK1UEugtQp/USrGiI1v762sDy3id3aor7bRC9ETyeot6lMHHrWoZ5hjUM1Qc=\n"
        "trusted comment: timestamp:1791649051\tfile:payload\tversion:0.2.0\n"
        "DDq2CLOEl5cQmC2eJRHlnZPVViOZsu1CjpPKQoei4A/XBfkDqGO0B+QMrcrHgEQ5qV3mne75tdFWhJpqUXh9AA=="
    )
    sig_b64 = base64.b64encode(raw_minisign.encode("utf-8")).decode("ascii")

    class _H(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if ".tar.gz" in self.path or ".app" in self.path:
                pkg = b"mock update archive payload content for minisign verification failure"
                self.send_response(200)
                self.send_header("Content-Type", "application/gzip")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(pkg)))
                self.end_headers()
                self.wfile.write(pkg)
                return
            addr = self.server.server_address
            server_port = addr[1] if isinstance(addr, tuple) else 0
            body = json.dumps(
                {
                    "version": "0.2.0",
                    "notes": "Bad signature test",
                    "platforms": {
                        "darwin-aarch64": {
                            "signature": sig_b64,
                            "url": f"http://127.0.0.1:{server_port}/Coperceive.app.tar.gz",
                        }
                    },
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            return

    server = HTTPServer(("127.0.0.1", 0), _H)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    page.add_init_script(
        f"""
        window.__COPERCEIVE_DESKTOP__ = true;
        window.__COPERCEIVE_TEST_ENV__ = true;
        window.__COPERCEIVE_UPDATE_URL__ = "http://127.0.0.1:{port}/latest.json";
        """
    )
    session = _Session(page, viewer_url)

    try:
        # The update notice is the main window's sidebar card (the Library), not a
        # banner over the viewer.
        session.page.goto(f"{viewer_url}/#/connect", wait_until="networkidle")

        # Update card appears
        session.page.wait_for_selector(".update-card", timeout=10000)
        banner_text = session.page.locator(".update-card").inner_text() or ""
        assert "coperceive 0.2.0 is ready" in banner_text

        # Click Install (restart into the update; the old "Restart now")
        session.page.locator(".update-card button", has_text="Install").click()

        # Expect error alert to appear with Retry button
        session.page.wait_for_selector(".update-card[role='alert']", timeout=5000)
        alert_text = session.page.locator(".update-card[role='alert']").inner_text() or ""
        assert "Retry" in alert_text
        assert any(
            term in alert_text.lower()
            for term in [
                "different key than the one provided",
                "signature verification failed",
            ]
        )
        assert "could not check for updates" not in alert_text.lower()

        # Assert restart flag was NOT recorded
        restarted = session.page.evaluate("() => Boolean(window.__COPERCEIVE_UPDATE_RESTART__)")
        assert not restarted, "Update with bad signature must not be installed"
    finally:
        context.close()
        server.shutdown()


def test_viewer_resizable_panels_and_persistence(browser: Browser, viewer_url: str) -> None:
    """Handles resize panels via keyboard and drag, double-click resets to default,
    and initial state restores layout sizes."""
    context = browser.new_context(viewport={"width": 1400, "height": 900})
    page = context.new_page()
    page.add_init_script(
        """
        window.__COPERCEIVE_TEST_ENV__ = true;
        window.__COPERCEIVE_INITIAL_STATE__ = {
            layout: { left_px: 310, right_px: 330, strip_px: 120 }
        };
        """
    )
    session = _Session(page, viewer_url)
    try:
        session.open()
        session.wait_status(SCENE_FULL)

        # 1. Restored initial state sizes
        sizes = page.evaluate("() => window.__COPERCEIVE_LAYOUT_SIZES__()")
        assert sizes["left_px"] == 310, f"Expected 310, got {sizes}"
        assert sizes["right_px"] == 330, f"Expected 330, got {sizes}"
        assert sizes["strip_px"] == 120, f"Expected 120, got {sizes}"

        # Resizer elements exist and carry aria attributes
        left_resizer = page.locator(".panel-resizer-left")
        assert left_resizer.get_attribute("role") == "separator"
        assert left_resizer.get_attribute("aria-valuenow") == "310"

        # 2. Keyboard resize on left resizer (ArrowRight increments by 10px)
        left_resizer.focus()
        page.keyboard.press("ArrowRight")
        sizes = page.evaluate("() => window.__COPERCEIVE_LAYOUT_SIZES__()")
        assert sizes["left_px"] == 320
        assert left_resizer.get_attribute("aria-valuenow") == "320"

        page.keyboard.press("ArrowLeft")
        sizes = page.evaluate("() => window.__COPERCEIVE_LAYOUT_SIZES__()")
        assert sizes["left_px"] == 310

        # 3. Double-click reset on left resizer
        left_resizer.dblclick()
        sizes = page.evaluate("() => window.__COPERCEIVE_LAYOUT_SIZES__()")
        assert sizes["left_px"] == 248  # DEFAULT_LEFT_PX
        assert left_resizer.get_attribute("aria-valuenow") == "248"

        # 4. Right resizer keyboard resize and reset
        right_resizer = page.locator(".panel-resizer-right")
        assert right_resizer.get_attribute("role") == "separator"
        right_resizer.focus()
        page.keyboard.press("ArrowLeft")  # ArrowLeft widens right panel
        sizes = page.evaluate("() => window.__COPERCEIVE_LAYOUT_SIZES__()")
        assert sizes["right_px"] == 340
        assert right_resizer.get_attribute("aria-valuenow") == "340"

        right_resizer.dblclick()
        sizes = page.evaluate("() => window.__COPERCEIVE_LAYOUT_SIZES__()")
        assert sizes["right_px"] == 268  # DEFAULT_RIGHT_PX

        # 5. Strip resizer
        strip_resizer = page.locator(".panel-resizer-strip")
        if strip_resizer.count() > 0:
            strip_resizer.focus()
            page.keyboard.press("ArrowUp")
            sizes = page.evaluate("() => window.__COPERCEIVE_LAYOUT_SIZES__()")
            assert sizes["strip_px"] == 130
            strip_resizer.dblclick()
            sizes = page.evaluate("() => window.__COPERCEIVE_LAYOUT_SIZES__()")
            assert sizes["strip_px"] == 96  # DEFAULT_STRIP_PX
    finally:
        context.close()


def _is_fullscreen(page: Page) -> bool:
    return bool(page.evaluate("Boolean(window.__COPERCEIVE_IS_FULLSCREEN__?.())"))


def test_viewer_fullscreen_mode(session: _Session) -> None:
    """Full screen hides side panels and camera strip, keeps timeline,
    toggles via button and 'F' key, exits via 'Esc', and typing 'F' in text input is ignored."""
    page = session.page
    session.wait_status(SCENE_FULL)

    # Panels visible initially
    assert page.locator("aside.panel:not(.panel-right)").is_visible()
    assert page.locator("aside.panel-right").is_visible()
    assert not _is_fullscreen(page)

    # Press 'f' to enter full screen
    page.keyboard.press("f")
    assert _is_fullscreen(page)
    assert page.locator(".workspace.is-fullscreen").is_visible()
    assert not page.locator("aside.panel:not(.panel-right)").is_visible()
    assert not page.locator("aside.panel-right").is_visible()
    assert page.locator(".timeline").is_visible()
    assert page.locator("button.fullscreen-exit-btn").is_visible()

    # Press 'Escape' to exit
    page.keyboard.press("Escape")
    assert not _is_fullscreen(page)
    assert page.locator("aside.panel:not(.panel-right)").is_visible()
    assert page.locator("aside.panel-right").is_visible()

    # Toolbar button toggles full screen
    fs_btn = page.locator(".top-actions button:has-text('Full Screen')")
    fs_btn.click()
    assert _is_fullscreen(page)
    assert page.locator(".top-actions button:has-text('Exit Full Screen')").is_visible()

    # Click Exit Full Screen button
    page.locator(".top-actions button:has-text('Exit Full Screen')").click()
    assert not _is_fullscreen(page)

    # Typing 'f' into an active text input must NOT toggle full screen
    page.evaluate("""() => {
        const input = document.createElement('input');
        input.id = 'test-typing-input';
        document.body.appendChild(input);
        input.focus();
    }""")
    page.keyboard.type("ffff")
    assert not _is_fullscreen(page)
    page.evaluate("""() => {
        const input = document.getElementById('test-typing-input');
        if (input) input.remove();
    }""")


def test_playback_during_resize_and_fullscreen_has_no_stall(session: _Session) -> None:
    """Resizing panels and toggling full screen during playback does not pause,
    drop play state, or introduce render stalls (> 350 ms).

    Panel resize runs smoothly during playback without stalling (gaps <= 350 ms).
    Toggling full screen in headless Chromium requires a one-off WebGL drawing buffer
    reallocation and bloom target resize across the transition frame. That single
    entry/exit transition frame is identified by timestamp; all other frames during
    playback, panel dragging, and full screen must remain <= 350 ms.
    """
    session.choose_scene(SCENE_BARE)
    session.wait_for(lambda: session.slider("aria-valuenow") == 0, "initial sample")
    page = session.page
    page.locator("button[aria-label=Play]").click()
    play_start = page.evaluate("performance.now()")
    page.wait_for_timeout(200)

    # Perform panel resize while playing
    page.evaluate("() => window.__COPERCEIVE_RESIZE_PANEL__?.('left', 320)")
    page.wait_for_timeout(200)

    # Toggle full screen with shortcut
    t_f_before = page.evaluate("performance.now()")
    page.keyboard.press("f")
    t_f_after = page.evaluate("performance.now()")
    page.wait_for_timeout(200)
    assert _is_fullscreen(page)

    # Exit full screen
    t_esc_before = page.evaluate("performance.now()")
    page.keyboard.press("Escape")
    t_esc_after = page.evaluate("performance.now()")
    page.wait_for_timeout(200)
    assert not _is_fullscreen(page)

    # Confirm still playing
    st = page.evaluate("() => window.__COPERCEIVE_PLAYBACK_STATE__()")
    assert st["playing"] is True, f"Playback must remain playing, got {st}"

    page.wait_for_timeout(600)
    stats = page.evaluate("window.__COPERCEIVE_FRAME_STATS__ || []")
    played = [stat for stat in stats if stat["at"] >= play_start]
    assert len(played) >= 8, played

    # Check frame gaps. The first two warm-up gaps are ignored per project standard.
    # The one-off canvas buffer reallocation at the exact moment of full-screen toggle
    # (entry and exit) is excluded by timestamp; all other frames must satisfy <= 350 ms.
    steady_gaps: list[float] = []
    transition_gaps: list[float] = []
    for i in range(3, len(played)):
        t_prev = float(played[i - 1]["at"])
        t_curr = float(played[i]["at"])
        gap = float(t_curr - t_prev)
        is_fs_toggle = (
            (t_prev <= float(t_f_before) <= t_curr)
            or (t_prev <= float(t_f_after) <= t_curr)
            or (t_prev <= float(t_esc_before) <= t_curr)
            or (t_prev <= float(t_esc_after) <= t_curr)
        )
        if is_fs_toggle:
            transition_gaps.append(gap)
        else:
            steady_gaps.append(gap)

    assert steady_gaps, played
    assert max(steady_gaps) <= 350, f"Steady gaps exceeded 350 ms: {steady_gaps}"

    # Bounded transition frames: full-screen toggle causes a one-off WebGL backing-buffer
    # reallocation and bloom target resize in Chromium (measured ~614 ms on entry,
    # ~1121 ms on exit in CI). Bound them <= 1500 ms so this transition cannot silently regress.
    assert transition_gaps, f"Expected full-screen transition frames, got {played}"
    assert max(transition_gaps) <= 1500, f"Transition gap exceeded 1500 ms: {transition_gaps}"


def test_desktop_wordmark_navigates_to_connect_never_landing(
    browser: Browser, viewer_url: str
) -> None:
    """In desktop runtime, clicking the wordmark in the viewer header navigates
    to Connect (Library) and never loads the marketing landing page."""
    context = browser.new_context(viewport={"width": 1400, "height": 900})
    page = context.new_page()
    page.add_init_script(
        """
        window.__COPERCEIVE_TEST_ENV__ = true;
        window.__COPERCEIVE_DESKTOP__ = true;
        """
    )
    session = _Session(page, viewer_url)
    try:
        session.open()
        session.wait_status(SCENE_FULL)

        brand_link = page.locator("header.topbar a.brand")
        assert brand_link.get_attribute("aria-label") == "Return to Library"
        assert brand_link.get_attribute("href") == "#/connect"

        brand_link.click()
        page.wait_for_timeout(300)

        assert page.locator("nav[role=tablist][aria-label='Connect navigation']").is_visible()
        lib_tab = page.locator("button[role=tab]", has_text="Library")
        assert lib_tab.is_visible()
        assert lib_tab.get_attribute("aria-selected") == "true"

        assert page.locator(".hero").count() == 0
        assert page.locator("text='Inspect both agents on one clock'").count() == 0

        page.evaluate("() => { window.location.hash = '#/'; }")
        page.wait_for_timeout(300)
        assert page.locator("nav[role=tablist][aria-label='Connect navigation']").is_visible()
        assert page.locator(".hero").count() == 0
    finally:
        context.close()


def test_previous_and_next_scene_buttons_and_keys(session: _Session) -> None:
    """|◀ ▶| and P/N move between prepared scenes; the first has no previous one."""
    page = session.page
    session.wait_status(SCENE_FULL)
    assert page.locator("button[aria-label='Previous scene (P)']").is_disabled()
    session.choose_scene(SCENE_BARE)
    page.locator("button[aria-label='Next scene (N)']").click()
    session.wait_status(FILLER_SCENES[0])
    page.keyboard.press("p")
    session.wait_status(SCENE_BARE)
    page.keyboard.press("n")
    session.wait_status(FILLER_SCENES[0])
    page.locator("details.keys summary").click()
    assert "previous or next scene" in page.locator(".keys-pop").inner_text()


def _play_once(session: _Session, scene_id: str) -> None:
    session.choose_scene(scene_id)
    page = session.page
    if page.locator("button[aria-label=Loop][aria-pressed=true]").count():
        page.locator("button[aria-label=Loop]").click()
    page.locator("button[aria-label=Play]").click()


def test_a_finished_scene_offers_the_next_one(session: _Session) -> None:
    """Without the setting a finished scene stops and offers the next scene."""
    _play_once(session, FILLER_SCENES[0])
    notice = session.page.locator(".scene-notice")
    session.wait_for(lambda: notice.count() == 1, "the end-of-scene heads-up")
    assert "Scene finished" in notice.inner_text()
    assert FILLER_SCENES[0] in session.status()  # it did not move on by itself
    notice.locator("button", has_text="View next scene (N)").click()
    session.wait_status(FILLER_SCENES[1])
    assert notice.count() == 0


def test_continue_to_the_next_scene_automatically(session: _Session) -> None:
    """With the setting on, the next scene plays at the end of this one."""
    session.page.evaluate(
        "window.dispatchEvent(new CustomEvent('coperceive-auto-next-scene', {detail: true}))"
    )
    _play_once(session, FILLER_SCENES[2])
    session.wait_status(FILLER_SCENES[3], timeout_s=10.0)
    session.wait_for(
        lambda: (
            session.page.locator("button[aria-label=Pause]").count() == 1
            or session.page.locator(".scene-notice").count() == 1
        ),
        "the next scene to play",
    )
    session.page.evaluate(
        "window.dispatchEvent(new CustomEvent('coperceive-auto-next-scene', {detail: false}))"
    )


def test_the_app_switches_scene_in_place_through_the_hash(session: _Session) -> None:
    """`#/viewer?scene=…` (how the desktop shows another scene of the same viewer
    job) switches the scene without reloading the page."""
    page = session.page
    page.evaluate("window.__SAME_PAGE__ = true")
    page.evaluate(f"window.location.hash = '#/viewer?scene={FILLER_SCENES[4]}'")
    session.wait_status(FILLER_SCENES[4])
    assert page.evaluate("window.__SAME_PAGE__") is True


def _viewpoints(session: _Session) -> list[str]:
    buttons = session.page.locator("[role=group][aria-label=Viewpoint] button")
    return [buttons.nth(i).inner_text().strip() for i in range(buttons.count())]


def test_generic_inspection_scene_opens_with_orbit_only(browser: Browser, tmp_path: Path) -> None:
    """A generic fixed-camera/fixed-LiDAR scene has no vehicle/UAV, so Orbit is the
    only viewpoint; it still plays and lists its cameras."""
    bundle = _bundle_dir()
    if bundle is None:
        _unavailable("no web bundle: set COPERCEIVE_WEB_DIST to a vite build directory")
    scenes = tmp_path / "scenes"
    examples = Path(__file__).resolve().parents[1] / "examples" / "generic" / "inspection"
    ingest(GenericAdapter(), examples, scenes, params={}, workers=1)
    app = create_app(root=scenes, token=None, static=bundle)
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, name="viewer-generic-e2e", daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started, "uvicorn did not start"
    page = browser.new_page(viewport={"width": 1400, "height": 900})
    page.add_init_script("window.__COPERCEIVE_TEST_ENV__ = true;")
    session = _Session(page, f"http://127.0.0.1:{port}")
    try:
        page.goto(f"{session.base}/#/viewer", wait_until="networkidle")
        session.wait_status("generic-inspection")
        session.wait_for(
            lambda: page.locator("#scene-id").inner_text() == "generic-inspection",
            "the generic inspection scene",
        )
        views = _viewpoints(session)
        assert "Orbit" in views
        assert "Chase" not in views
        assert "Drone" not in views
        assert page.get_by_role("switch", name="Road map", exact=True).count() == 0
    finally:
        page.close()
        server.should_exit = True


def test_views_and_layers_follow_what_the_scene_has(session: _Session) -> None:
    """5d: a scene with a UAV offers Drone; one without does not; a scene without
    cameras has no Camera view and no Frustums layer. No dataset names involved."""
    page = session.page
    session.wait_status(SCENE_FULL)
    assert "Drone" in _viewpoints(session)  # vehicle + UAV, like Griffin
    page.locator("button[aria-label='Drone viewpoint (4)']").click()
    assert (
        page.locator("button[aria-label='Drone viewpoint (4)']").get_attribute("aria-pressed")
        == "true"
    )

    session.choose_scene(SCENE_BARE)  # a vehicle with a camera, no UAV (OPV2V-like)
    session.wait_for(lambda: "Drone" not in _viewpoints(session), "the Drone view to go")
    assert (
        page.locator("button[aria-label='Orbit viewpoint (1)']").get_attribute("aria-pressed")
        == "true"
    )
    assert "Camera" in _viewpoints(session)
    page.keyboard.press("4")  # no UAV: the shortcut does nothing
    assert (
        page.locator("button[aria-label='Orbit viewpoint (1)']").get_attribute("aria-pressed")
        == "true"
    )

    session.choose_scene(FILLER_SCENES[0])  # a vehicle only: no cameras
    session.wait_for(lambda: "Camera" not in _viewpoints(session), "the Camera view to go")
    layers = page.locator("details:has(summary:text('Layers')) .checks").inner_text()
    # Neither "Camera frustums" nor "Frustum images" without a camera.
    assert "frustum" not in layers.lower() and "Boxes" in layers, layers


def test_chase_holds_the_vehicles_last_pose_and_never_the_birds_eye_view(
    session: _Session,
) -> None:
    """Bird's-eye, then Chase, at a sample where the chased vehicle has no pose. The
    cooperative fixture's vehicle has poses at 0, 100000, 200000 and 300000 µs only, so
    50000 µs has none: chase names the vehicle and the time of the pose it holds (in seconds,
    as on the timeline), however often the view changes. (The camera itself is checked in
    web/src/viewer/viewGoals.test.ts.)"""
    page = session.page
    session.wait_status(f"{SCENE_FULL} at 0 µs")
    bird = page.locator('button[aria-label="Bird\'s-eye viewpoint (2)"]')
    chase = page.locator("button[aria-label='Chase viewpoint (3)']")
    held = "No pose for Vehicle 1 at this sample, so chase is holding its pose from 0.0 s."

    page.keyboard.press("2")
    session.wait_for(lambda: bird.get_attribute("aria-pressed") == "true", "Bird's-eye")
    page.keyboard.press("ArrowRight")
    session.wait_status("at 50000 µs")
    session.wait_status("bird's-eye is holding")

    for _ in range(3):  # back and forth: in chase the note is always chase's own
        page.keyboard.press("3")
        session.wait_for(lambda: chase.get_attribute("aria-pressed") == "true", "Chase")
        status = session.wait_status(held)
        assert "bird's-eye" not in status, status
        page.keyboard.press("2")
        session.wait_for(lambda: bird.get_attribute("aria-pressed") == "true", "Bird's-eye")
        session.wait_status("bird's-eye is holding")

    page.keyboard.press("3")
    session.wait_status(held)
    page.keyboard.press("ArrowRight")  # 100000 µs: the vehicle has a pose again
    session.wait_status("at 100000 µs")
    session.wait_for(lambda: "holding" not in session.status(), "no hold note with a live pose")


def test_the_unified_toolbar_keeps_clear_of_the_traffic_lights(
    browser: Browser, viewer_url: str
) -> None:
    """5c: with the native title bar hidden, nothing in the top bar starts under
    the macOS traffic lights (16 px in, about 52 px wide) at any window width,
    the bar never wraps, empty space drags the window, and full screen gives the
    space back."""
    probe = """() => {
        const bar = document.querySelector('header.topbar');
        const wanted = 'a, button, summary, [role=button], input, select';
        const controls = [...bar.querySelectorAll(wanted)].filter((el) => {
            const r = el.getBoundingClientRect();
            return r.width > 0 && r.height > 0;
        });
        return {
            overlay: document.documentElement.dataset.titlebar,
            drag: bar.hasAttribute('data-tauri-drag-region'),
            left: Math.min(...controls.map((el) => el.getBoundingClientRect().left)),
            height: bar.getBoundingClientRect().height,
            padding: parseFloat(getComputedStyle(bar).paddingLeft),
        };
    }"""
    for width in (900, 1200, 1600):
        # A display larger than the window, as on a desktop (headless Chromium
        # otherwise reports the window size as the screen, which reads as full
        # screen; resizing the viewport resets it, so one page per width).
        page = browser.new_page(
            viewport={"width": width, "height": 700}, screen={"width": 2560, "height": 1440}
        )
        page.add_init_script(
            "window.__COPERCEIVE_TEST_ENV__ = true; window.__COPERCEIVE_DESKTOP__ = true;"
            " window.__COPERCEIVE_TITLEBAR__ = 'overlay';"
        )
        session = _Session(page, viewer_url)
        session.open()
        state = page.evaluate(probe)
        assert state["overlay"] == "overlay" and state["drag"], state
        assert state["left"] >= 76, (width, state)
        assert state["height"] <= 60, (width, state)  # one row, no wrap
        if width == 1600:
            page.evaluate("document.documentElement.dataset.fullscreen = 'true'")
            assert page.evaluate(probe)["padding"] == 12
        assert session.errors == [], session.errors
        page.close()


def test_switching_tabs_keeps_each_tab_mounted(session: _Session) -> None:
    """Bug: an HPC dataset opened, a visit to Get Data, and back it had reset. A tab
    now stays mounted (hidden) once shown: the same panel comes back, state intact."""
    page = session.page
    page.goto(f"{session.base}/#/connect", wait_until="networkidle")
    visible = page.locator(".tab-panel:not([hidden])")
    page.locator("nav button", has_text="Get Data").click()
    page.evaluate("document.querySelector('.tab-panel:not([hidden])').dataset.mark = 'kept'")
    page.locator("nav button", has_text="Library").click()
    page.wait_for_function(
        "() => !document.querySelector('.tab-panel:not([hidden])')?.dataset.mark"
    )
    page.locator("nav button", has_text="Get Data").click()
    page.wait_for_function(
        "() => document.querySelector('.tab-panel:not([hidden])')?.dataset.mark === 'kept'"
    )
    assert visible.count() == 1


# v0.1.1 scene viewer layout: what each new element
# shows comes from the scene, and what the scene lacks is not offered.


def _frames(session: _Session, scene_id: str) -> list[dict[str, object]]:
    """Every frame of a scene, read from the API outside the page's own cache."""
    found: object = session.page.evaluate(
        """async (scene) => {
            const base = `/api/scenes/${encodeURIComponent(scene)}`;
            const summary = await (await fetch(base)).json();
            const out = [];
            for (const t of summary.times_us) {
              out.push(await (await fetch(`${base}/frame?time_us=${t}`)).json());
            }
            return out;
        }""",
        scene_id,
    )
    assert isinstance(found, list)
    return cast(list[dict[str, object]], found)


def test_the_top_bar_places_the_scene_and_names_the_connection(session: _Session) -> None:
    """‹ scene › with its place in the list; the right side says where scenes come from."""
    page = session.page
    order = sorted([SCENE_FULL, SCENE_BARE, *FILLER_SCENES])
    assert page.locator(".crumb-count").inner_text() == f"1 of {len(order)}"
    assert page.locator("button[aria-label='Previous scene (P)']").is_disabled()
    page.locator("button[aria-label='Next scene (N)']").click()
    session.wait_status(order[1])
    assert page.locator(".crumb-count").inner_text() == f"2 of {len(order)}"
    host = session.base.split("://", 1)[1]
    assert page.locator(".topbar .crumb .conn-state").inner_text() == f"Server · {host}"


def test_layer_rows_count_what_the_sample_draws(session: _Session) -> None:
    """Points, Boxes and Camera frustums count this sample; Road map names the map."""
    page = session.page
    step = page.locator("button[aria-label='Step forward']")
    step.click()
    step.click()
    session.wait_status("at 100000 µs. 1 points")

    def meta(name: str) -> str:
        row = page.get_by_role("switch", name=name, exact=True)
        return row.locator(".eye-meta").inner_text()

    assert meta("Points") == "1"
    assert meta("Boxes") == "6"
    assert meta("Camera frustums") == "2"
    assert meta("Road map") == "Town03"


def test_rows_the_scene_cannot_fill_are_not_offered(session: _Session) -> None:
    """No map: no Road map row (the reason stays). No cameras: no frustum rows."""
    page = session.page
    session.choose_scene(SCENE_BARE)  # no Town06 map
    session.wait_for(
        lambda: page.get_by_role("switch", name="Road map", exact=True).count() == 0,
        "the Road map row to go",
    )
    assert page.get_by_role("switch", name="Axes", exact=True).count() == 1
    assert "Map: no map for Town06." in page.locator(".panel .empty-state").all_inner_texts()
    session.choose_scene(FILLER_SCENES[0])  # a vehicle only: no cameras
    session.wait_for(
        lambda: page.get_by_role("switch", name="Camera frustums", exact=True).count() == 0,
        "the frustum rows to go",
    )
    assert page.get_by_role("switch", name="Frustum images", exact=True).count() == 0
    assert page.locator(".cam-strip").count() == 0


def test_sweep_gaps_mark_the_samples_without_lidar(session: _Session) -> None:
    """A marker per sample whose frame has no point sensor with points, and their count."""
    page = session.page
    frames = _frames(session, SCENE_FULL)
    expected = [
        index
        for index, frame in enumerate(frames)
        if not any(
            int(cast(dict[str, object], sensor)["count"]) > 0  # pyright: ignore[reportArgumentType]
            for sensor in cast(list[object], frame["point_sensors"])
        )
    ]
    assert 0 < len(expected) < len(frames), expected  # the fixture has both kinds
    session.wait_for(
        lambda: page.locator(".marker-gap").count() == len(expected), "the sweep-gap markers"
    )
    titles = [
        page.locator(".marker-gap").nth(i).get_attribute("title")
        for i in range(page.locator(".marker-gap").count())
    ]
    assert titles == [f"No lidar sweep at sample {index + 1}" for index in expected]
    assert page.locator(".gap-legend").inner_text().strip() == f"{len(expected)} sweep gaps"
    session.choose_scene(SCENE_BARE)  # no lidar at all: nothing is a gap
    session.wait_for(lambda: page.locator(".marker-gap").count() == 0, "no gap markers")
    assert page.locator(".gap-legend").inner_text().strip() == ""


def test_the_camera_strip_counts_boxes_per_camera(session: _Session) -> None:
    """Each thumbnail says how many boxes it sees; never more than the sample draws."""
    page = session.page
    step = page.locator("button[aria-label='Step forward']")
    step.click()
    step.click()
    session.wait_status("at 100000 µs. 1 points")
    counts = page.locator(".cam-thumb-count").all_inner_texts()
    assert len(counts) == 2, counts
    for text in counts:
        number, word = text.split()
        assert word in {"box", "boxes"} and 0 <= int(number) <= 6, counts


def test_the_radar_hides_and_stays_hidden(browser: Browser, viewer_url: str) -> None:
    """Hide removes the radar picture; the choice is kept for the next visit."""
    page = browser.new_page(viewport={"width": 1600, "height": 1000})
    session = _Session(page, viewer_url)
    session.open()
    radar = page.locator(".radar-card")
    assert radar.locator("svg").count() == 1
    assert "Centred on Vehicle 1" in radar.inner_text()
    radar.get_by_role("button", name="Hide").click()
    assert radar.locator("svg").count() == 0
    assert _stored_view(session)["radarOpen"] is False
    page.reload(wait_until="networkidle")
    session.wait_status(SCENE_FULL)
    assert page.locator(".radar-card svg").count() == 0
    page.locator(".radar-card").get_by_role("button", name="Show").click()
    assert page.locator(".radar-card svg").count() == 1
    assert session.errors == [], session.errors
    page.close()


def test_the_stage_chips_say_the_view_and_the_frame(session: _Session) -> None:
    """Title chip: viewpoint and time; frame chip: the world frame and view width; the
    mode buttons keep their names (the key hint is drawn, not text)."""
    page = session.page
    assert page.locator(".status-pill").inner_text().startswith("Orbit · t = ")
    session.wait_for(
        lambda: page.locator(".frame-pill").inner_text().startswith("ENU frame · "),
        "the view width",
    )
    assert page.locator(".frame-pill").inner_text().endswith(" m")
    assert page.locator(".scale-bar").is_visible()
    assert _viewpoints(session)[0] == "Orbit"


NOISE_RUN = "trained-noisy"
NOISE_LABEL = "noise-free (trained with delay + location noise)"


@pytest.fixture
def noise_viewer_url(tmp_path: Path) -> Iterator[str]:
    """The usual roots plus a second evaluated run whose ``run.json`` says the plugin sent
    every frame noise-free (``eval_noise``) for a checkpoint trained with delay and
    location noise (``trained_with_noise``). Its own server, so the module's runs stay as
    the other tests expect them."""
    bundle = _bundle_dir()
    if bundle is None:
        _unavailable("no web bundle: set COPERCEIVE_WEB_DIST to a vite build directory")
    scenes, maps, predictions = _write_roots(tmp_path)
    meta, boxes = synthetic_predictions(_full_scene())
    provenance: dict[str, object] = {
        "eval_noise": "none",
        "trained_with_noise": {
            "async": True,
            "async_mode": "sim",
            "async_overhead": 100,
            "loc_err": True,
            "xyz_std": 0.2,
            "ryp_std": 0.2,
            "seed": 25,
        },
    }
    noisy = replace(meta, run_id=NOISE_RUN, provenance=provenance)
    write_run(predictions, NOISE_RUN, noisy, tuple(replace(b, scene_id=SCENE_FULL) for b in boxes))
    report = evaluate_run(
        scenes, predictions, NOISE_RUN, DEFAULT_CONFIG, created_utc="2026-10-17T00:00:00Z"
    )
    assert report.evaluated == (SCENE_FULL,), report
    app = create_app(root=scenes, token=None, maps=maps, predictions=predictions, static=bundle)
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, name="viewer-noise-e2e", daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started, "uvicorn did not start"
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)


def test_a_noise_free_run_of_a_noisy_checkpoint_says_so(
    browser: Browser, noise_viewer_url: str
) -> None:
    """A run evaluated noise-free with a checkpoint trained with delay and location noise
    gets one muted line in the Predictions block, for run A and prefixed ``B:`` for the
    compared run; the run menu keeps the plain run ids."""
    page = browser.new_page(viewport={"width": 1400, "height": 900})
    session = _Session(page, noise_viewer_url)
    try:
        session.open()
        block = page.locator("details", has=page.locator("summary", has_text="Predictions"))
        run = page.locator("#prediction-run")
        session.wait_for(lambda: run.count() == 1, "the run menu")
        run.click()
        options = page.locator("[role=option]")
        session.wait_for(lambda: options.count() >= 2, "the run options")
        labels = sorted(options.nth(i).inner_text().strip() for i in range(options.count()))
        assert labels == sorted(["synthetic", NOISE_RUN]), labels
        page.get_by_role("option", name=NOISE_RUN, exact=True).click()
        session.wait_for(lambda: run.inner_text().strip() == NOISE_RUN, "the noisy run chosen")
        noise = block.locator(".pred-noise")
        session.wait_for(lambda: noise.count() == 1, "the noise line")
        assert noise.inner_text().strip() == NOISE_LABEL
        assert NOISE_LABEL in block.inner_text()
        assert run.inner_text().strip() == NOISE_RUN  # the menu label is unchanged

        # The synthetic run reported nothing: no line for A, and B's line once compared.
        run.click()
        page.get_by_role("option", name="synthetic", exact=True).click()
        session.wait_for(lambda: run.inner_text().strip() == "synthetic", "the synthetic run")
        session.wait_for(lambda: noise.count() == 0, "no noise line for a run without one")
        compare = page.locator("#prediction-compare")
        session.wait_for(lambda: compare.count() == 1, "the compare menu")
        compare.click()
        page.get_by_role("option", name=f"B: {NOISE_RUN}", exact=True).click()
        session.wait_for(lambda: noise.count() == 1, "the compared run's noise line")
        assert noise.inner_text().strip() == f"B: {NOISE_LABEL}"
        assert run.inner_text().strip() == "synthetic"
        assert session.errors == [], session.errors
    finally:
        page.close()


PRESET_A = "preset-a"
PRESET_B = "preset-b"
LEGACY_PLAIN = "legacy-plain"
GRIFFIN_IOU = "griffin-25m-acceptance-iou-v1"
GRIFFIN_IOU_MAPPED = "griffin-25m-acceptance-iou-mapped-v1"


@dataclass(frozen=True)
class _PresetViewer:
    url: str
    # The ``warning:`` line ``coperceive eval compare`` printed for PRESET_A and each run.
    warnings: dict[str, str]


def _eval_compare_warning(scenes: Path, predictions: Path, a_id: str, b_id: str) -> str:
    """The one ``warning:`` line ``coperceive eval compare`` prints for two runs."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        main(
            [
                "eval",
                "compare",
                a_id,
                b_id,
                "--root",
                str(scenes),
                "--predictions",
                str(predictions),
            ]
        )
    lines = [line for line in out.getvalue().splitlines() if line.startswith("warning: ")]
    assert len(lines) == 1, out.getvalue()
    return lines[0]


@pytest.fixture
def preset_viewer(tmp_path: Path) -> Iterator[_PresetViewer]:
    """The usual roots plus three runs of the same boxes that ``eval compare`` accepts as a
    pair (one threshold list, the legacy protocol label): two scored under the two Griffin
    IoU presets and one scored under the legacy rules without a preset. ``synthetic`` is
    scored under the default protocol, so the viewer does not offer it beside them. Its own
    server, as for the noise test."""
    bundle = _bundle_dir()
    if bundle is None:
        _unavailable("no web bundle: set COPERCEIVE_WEB_DIST to a vite build directory")
    scenes, maps, predictions = _write_roots(tmp_path)
    meta, boxes = synthetic_predictions(_full_scene())
    rows = tuple(replace(b, scene_id=SCENE_FULL) for b in boxes)
    legacy = replace(DEFAULT_CONFIG, ranking_scope="pooled", gt_scope="ego_only")
    for run_id, preset_id in (
        (PRESET_A, GRIFFIN_IOU),
        (PRESET_B, GRIFFIN_IOU_MAPPED),
        (LEGACY_PLAIN, None),
    ):
        preset = None if preset_id is None else get_preset(preset_id)
        write_run(predictions, run_id, replace(meta, run_id=run_id), rows)
        report = evaluate_run(
            scenes,
            predictions,
            run_id,
            legacy if preset is None else preset.config,
            created_utc="2026-10-17T00:00:00Z",
            preset=None if preset is None else preset.reference,
            record_preset=preset is not None,
        )
        assert report.evaluated == (SCENE_FULL,), report
    warnings = {
        other: _eval_compare_warning(scenes, predictions, PRESET_A, other)
        for other in (PRESET_B, LEGACY_PLAIN)
    }
    app = create_app(root=scenes, token=None, maps=maps, predictions=predictions, static=bundle)
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, name="viewer-preset-e2e", daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started, "uvicorn did not start"
    yield _PresetViewer(f"http://127.0.0.1:{port}", warnings)
    server.should_exit = True
    thread.join(timeout=10)


def test_the_compare_menu_warns_when_the_evaluation_presets_differ(
    browser: Browser, preset_viewer: _PresetViewer
) -> None:
    """A run scored under an evaluation preset names it in the Predictions block and beside
    the protocol in the scores panel. Comparing it with a run scored under another preset,
    or under none, keeps both runs and their numbers and shows the line ``eval compare``
    printed for the same pair (both pairs are ones it accepts); a run compared with nothing,
    or a run without a preset, shows no preset line and no warning."""
    page = browser.new_page(viewport={"width": 1400, "height": 900})
    session = _Session(page, preset_viewer.url)
    try:
        session.open()
        block = page.locator("details", has=page.locator("summary", has_text="Predictions"))
        run = page.locator("#prediction-run")
        session.wait_for(lambda: run.count() == 1, "the run menu")
        run.click()
        page.get_by_role("option", name=PRESET_A, exact=True).click()
        session.wait_for(lambda: run.inner_text().strip() == PRESET_A, "the preset run chosen")
        line = block.locator(".pred-preset")
        session.wait_for(lambda: line.count() == 1, "the preset line")
        assert line.inner_text().strip() == f"evaluation preset: {GRIFFIN_IOU}"
        warning = block.locator(".pred-warning")
        assert warning.count() == 0, "no warning before a run is compared"

        compare = page.locator("#prediction-compare")
        compare.click()
        options = page.locator("[role=option]")
        session.wait_for(lambda: options.count() == 3, "None and the two runs of its protocol")
        page.get_by_role("option", name=f"B: {LEGACY_PLAIN}", exact=True).click()
        session.wait_for(lambda: warning.count() == 1, "the warning for a run without a preset")
        assert warning.inner_text().strip() == preset_viewer.warnings[LEGACY_PLAIN]
        assert "no evaluation preset" in preset_viewer.warnings[LEGACY_PLAIN]
        assert warning.get_attribute("role") == "status"
        panel = page.locator(".eval-preset").first
        session.wait_for(lambda: page.locator(".eval-preset").count() >= 1, "the panel's line")
        assert panel.inner_text().strip() == f"evaluation preset: {GRIFFIN_IOU} · B: none"
        # A warning, not a refusal: run B's numbers are beside run A's.
        session.wait_for(lambda: page.locator(".eval-grid .delta").count() > 0, "the B deltas")

        compare.click()
        page.get_by_role("option", name=f"B: {PRESET_B}", exact=True).click()
        expected = preset_viewer.warnings[PRESET_B]
        assert GRIFFIN_IOU_MAPPED in expected
        session.wait_for(lambda: warning.inner_text().strip() == expected, "the two-preset warning")
        session.wait_for(
            lambda: (
                panel.inner_text().strip()
                == f"evaluation preset: {GRIFFIN_IOU} · B: {GRIFFIN_IOU_MAPPED}"
            ),
            "both presets beside the protocol",
        )

        compare.click()
        page.get_by_role("option", name="None", exact=True).click()
        session.wait_for(lambda: warning.count() == 0, "no warning without a compared run")
        run.click()
        page.get_by_role("option", name="synthetic", exact=True).click()
        session.wait_for(lambda: run.inner_text().strip() == "synthetic", "the plain run")
        session.wait_for(lambda: line.count() == 0, "no preset line for a run without one")
        assert page.locator(".eval-preset").count() == 0
        assert session.errors == [], session.errors
    finally:
        page.close()


def _pose_chart_x(session: _Session, name: str, sample: int, samples: int) -> tuple[float, float]:
    """The viewport point on a "Pose over time" chart that stands for one sample (the time
    axis runs from the first sample to the last across the plot's width)."""
    plot = session.page.locator(f'[role=slider][aria-label="{name}"]')
    plot.scroll_into_view_if_needed()
    box = plot.bounding_box()
    assert box is not None, name
    return box["x"] + box["width"] * sample / (samples - 1), box["y"] + box["height"] / 2


def _has_pose(frame: dict[str, object], agent_id: str) -> bool:
    """Whether the frame API gives that agent a pose at this sample."""
    for agent in cast(list[dict[str, object]], frame["agents"]):
        if agent["agent_id"] == agent_id:
            return agent["pose"] is not None
    return False


def test_pose_over_time_seeks_counts_missing_poses_and_updates_ten_times_a_second(
    session: _Session, shots: Path
) -> None:
    """The side panel's "Pose over time" section. On the cooperative scene: four charts for
    the chased vehicle, the count of samples where it has no pose (read from the frame API,
    not assumed) and each chart's text alternative. On the 30-sample scene: a click and a
    drag on a chart seek the viewer, and with a chart focused an arrow key steps exactly one
    sample (the viewer's own window handler must not step a second time). During 4x
    playback a chart is redrawn at most ten times per second."""
    page = session.page
    frames = _frames(session, SCENE_FULL)
    without_pose = [index for index, frame in enumerate(frames) if not _has_pose(frame, "vehicle")]
    assert 1 < len(without_pose) < len(frames), without_pose  # the fixture has both kinds

    card = page.locator(".pose-card")
    card.scroll_into_view_if_needed()
    assert card.locator("[role=slider]").count() == 0, "closed: no chart yet"
    card.get_by_role("button", name="Show").click()
    body = card.locator(".pose-body")
    # Paused, the viewer reads every frame for its telemetry series, so the log fills.
    session.wait_for(
        lambda: body.get_attribute("data-loaded") == str(len(frames)), "every sample loaded"
    )
    charts = card.locator("[role=slider]")
    names = [charts.nth(i).get_attribute("aria-label") for i in range(charts.count())]
    assert names == ["Roll over time", "Pitch over time", "Yaw over time", "Speed over time"]
    assert card.locator("#pose-agent").inner_text().strip() == "Vehicle 1"
    assert body.get_attribute("data-missing") == str(len(without_pose))
    count_text = f"{len(without_pose)} samples without a pose"
    assert card.locator(".pose-missing").inner_text() == count_text
    assert card.locator(".pose-loaded").inner_text() == f"All {len(frames)} samples loaded."
    assert card.get_by_role("button", name="Load all poses").count() == 0
    assert card.locator(".linechart-shade").count() == 0
    yaw_text = f"Yaw: now 0.0°. Minimum 0.0°, maximum 0.0°. At 0.0 s, sample 1 of {len(frames)}."
    assert charts.nth(2).get_attribute("aria-valuetext") == yaw_text
    assert "nose down" in (card.locator('[title^="Pitch:"]').get_attribute("title") or "")
    card.screenshot(path=str(shots / "pose-over-time.png"))

    # The section stays open across scenes; the 30-sample scene has a pose at every sample.
    session.choose_scene(SCENE_BARE)
    session.wait_for(
        lambda: body.get_attribute("data-loaded") == str(BARE_SAMPLES), "the bare scene loaded"
    )
    assert card.locator(".pose-missing").inner_text() == "No samples without a pose"
    speed = card.locator('[role=slider][aria-label="Speed over time"]')

    # Click-to-seek: the point for sample 20 seeks the viewer there and pauses nothing new.
    page.mouse.click(*_pose_chart_x(session, "Speed over time", 20, BARE_SAMPLES))
    session.wait_for(lambda: session.slider("aria-valuenow") == 20, "the click to seek")
    session.wait_status(f"{SCENE_BARE} at 2000000 µs")
    session.wait_for(lambda: speed.get_attribute("aria-valuenow") == "20", "the chart cursor")
    speed_text = "Speed: now 10.0 m/s. Minimum 10.0 m/s, maximum 10.0 m/s."
    assert speed.get_attribute("aria-valuetext") == f"{speed_text} At 2.0 s, sample 21 of 30."

    # Drag: press on sample 5, release on sample 12.
    page.mouse.move(*_pose_chart_x(session, "Roll over time", 5, BARE_SAMPLES))
    page.mouse.down()
    session.wait_for(lambda: session.slider("aria-valuenow") == 5, "the press to seek")
    page.mouse.move(*_pose_chart_x(session, "Roll over time", 12, BARE_SAMPLES), steps=6)
    page.mouse.up()
    session.wait_for(lambda: session.slider("aria-valuenow") == 12, "the drag to seek")

    # Keyboard: with a chart focused, one arrow key is one sample.
    pitch = card.locator('[role=slider][aria-label="Pitch over time"]')
    pitch.focus()
    assert page.evaluate("document.activeElement.getAttribute('aria-label')") == "Pitch over time"
    page.keyboard.press("ArrowRight")
    session.wait_for(lambda: session.slider("aria-valuenow") == 13, "one step forward")
    page.wait_for_timeout(250)
    assert session.slider("aria-valuenow") == 13, "the window key handler did not step again"
    page.keyboard.press("ArrowLeft")
    page.keyboard.press("ArrowLeft")
    session.wait_for(lambda: session.slider("aria-valuenow") == 11, "two steps back")
    page.wait_for_timeout(250)
    assert session.slider("aria-valuenow") == 11
    session.wait_for(lambda: pitch.get_attribute("aria-valuenow") == "11", "the chart to follow")
    assert page.locator("button[aria-label=Play]").count() == 1  # seeking never starts playback

    # Playback at 4x moves 40 samples a second; a chart may redraw at most 10 times a second.
    page.evaluate(
        """() => {
            const chart = document.querySelector('[role=slider][aria-label="Speed over time"]');
            window.__poseChartUpdates = 0;
            new MutationObserver((records) => { window.__poseChartUpdates += records.length; })
              .observe(chart, { attributes: true, attributeFilter: ['aria-valuenow'] });
        }"""
    )
    page.locator("button[aria-label=Play]").click()
    page.keyboard.press("]")
    page.keyboard.press("]")
    assert page.locator("button[aria-label='Speed 4×'][aria-pressed=true]").count() == 1
    page.wait_for_timeout(300)
    read = "() => [window.__poseChartUpdates, performance.now()]"
    first = cast(list[float], page.evaluate(read))
    page.wait_for_timeout(1200)
    second = cast(list[float], page.evaluate(read))
    page.locator("button[aria-label=Pause]").click()
    updates = second[0] - first[0]
    elapsed_ms = second[1] - first[1]
    assert updates >= 3, (updates, elapsed_ms)  # it does follow playback
    assert updates <= elapsed_ms / 100 + 1, (updates, elapsed_ms)


# Measure tool. Its own scene and server: two tracked boxes that move, a box without a
# track id and two lidar points, at world positions whose distances are exact to two
# decimals. Every number below is made up for the fixture.
SCENE_MEASURE = "Measure-000"
BOX_A = (6.0, -1.8, 0.75)  # track 7 at 0 µs
BOX_B = (10.8, 1.8, 3.25)  # track 8 at 0 µs: 4.8 m, 3.6 m and 2.5 m from A along x, y and z
CONE = (8.0, -7.0, 0.5)  # no track id
LIDAR_POINT = (4.0, 5.0, 0.25)
NO_NUMBERS = ["—", "—", "—"]


def _measure_scene() -> Scene:
    """A parked vehicle with a lidar and a camera. Tracks 7 and 8 are 6.00 m apart on the
    ground and 6.50 m in 3D at 0 µs, 12.00 m and 13.00 m at 100 000 µs; track 8 has no box
    at 200 000 µs. The cone never has a track id. Boxes are given in the world frame."""
    times = (0, 100_000, 200_000)

    def box(
        time_us: int, track: str | None, category: str, center: tuple[float, float, float]
    ) -> Annotation:
        side = 1.0 if category == "cone" else 1.5
        return Annotation(
            "vehicle",
            time_us,
            track,
            category,
            center,
            (side, side, side),
            SE3.identity(),
            None,
            BoxFrame.WORLD,
        )

    vehicle = Agent(
        "vehicle", AgentType.VEHICLE, tuple(StampedPose(t, SE3.identity()) for t in times)
    )
    camera = Sensor(
        "front",
        "vehicle",
        Modality.CAMERA,
        SE3.identity(),
        1920,
        1080,
        1000.0,
        1000.0,
        960.0,
        540.0,
    )
    return Scene(
        schema_version=SCHEMA_VERSION,
        scene_id=SCENE_MEASURE,
        world_frame="ENU",
        clock=Clock("us", "measure fixture, 10 Hz"),
        agents=display_names((vehicle,)),
        sensors=(Sensor("lidar_top", "vehicle", Modality.LIDAR, SE3.identity()), camera),
        annotations=(
            box(0, "7", "car", BOX_A),
            box(0, "8", "car", BOX_B),
            box(0, None, "cone", CONE),
            box(100_000, "7", "car", (7.0, -1.8, 0.75)),
            box(100_000, "8", "car", (16.6, 5.4, 5.75)),
            box(100_000, None, "cone", CONE),
            box(200_000, "7", "car", (7.0, -1.8, 0.75)),
        ),
        objects=(),
        point_clouds=(
            PointCloud(
                "vehicle",
                "lidar_top",
                0,
                2,
                struct.pack("<8f", *LIDAR_POINT, 1.0, 12.0, -6.0, 0.5, 1.0),
            ),
        ),
        images=tuple(ImageRef("vehicle", "front", t, f"vehicle/front/{t:07d}.png") for t in times),
    )


@pytest.fixture(scope="module")
def measure_viewer_url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    bundle = _bundle_dir()
    if bundle is None:
        _unavailable("no web bundle: set COPERCEIVE_WEB_DIST to a vite build directory")
    scenes = tmp_path_factory.mktemp("measure") / "scenes"
    scene = _measure_scene()
    write_scene(scene, scenes / SCENE_MEASURE)
    for image in scene.images:
        target = scenes / SCENE_MEASURE / image.path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(_PNG)
    (scenes / SCENE_MEASURE / "COMPLETE.json").write_text("{}\n", encoding="utf-8")
    app = create_app(root=scenes, token=None, static=bundle)
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, name="viewer-measure-e2e", daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started, "uvicorn did not start"
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)


@pytest.fixture
def measuring(browser: Browser, measure_viewer_url: str) -> Iterator[_Session]:
    """A page on the measure scene at its first sample. Reduced motion, so a viewpoint
    change snaps instead of easing and the camera is still when a test clicks."""
    page = browser.new_page(viewport={"width": 1400, "height": 900}, reduced_motion="reduce")
    try:
        session = _Session(page, measure_viewer_url)
        page.goto(f"{session.base}/#/viewer", wait_until="networkidle")
        session.wait_status(f"{SCENE_MEASURE} at 0 µs")
        yield session
        assert session.errors == [], session.errors
    finally:
        page.close()


def _on_screen(session: _Session, world: tuple[float, float, float]) -> tuple[float, float]:
    """Page coordinates of a world point, read once the camera has stopped moving."""
    page = session.page
    last: list[float] | None = None
    for _ in range(80):
        now = cast(
            list[float] | None,
            page.evaluate(
                "(p) => window.__COPERCEIVE_MEASURE__.project(p[0], p[1], p[2])", list(world)
            ),
        )
        if now is not None and last is not None:
            if abs(now[0] - last[0]) < 0.25 and abs(now[1] - last[1]) < 0.25:
                return now[0], now[1]
        last = now
        page.wait_for_timeout(120)
    raise AssertionError(f"{world} never came to rest on screen (last: {last})")


def _click_world(session: _Session, world: tuple[float, float, float], dx: float = 0.0) -> None:
    """A real mouse click where the world point is drawn, `dx` pixels to its right."""
    x, y = _on_screen(session, world)
    under = session.page.evaluate(
        "([x, y]) => document.elementFromPoint(x, y)?.className ?? ''", [x + dx, y]
    )
    assert "viewer-canvas" in str(under), f"{world} is under {under!r}, not the 3D view"
    session.page.mouse.click(x + dx, y)


def _measure_card(session: _Session) -> str:
    card = session.page.locator("section[aria-label='Measure']")
    return (card.text_content() or "") if card.count() == 1 else ""


def _measure_numbers(session: _Session) -> list[str]:
    """3D distance, ground distance, height difference, as the card prints them."""
    values = session.page.locator("section[aria-label='Measure'] .stat-grid dd")
    return [(values.nth(i).text_content() or "").strip() for i in range(values.count())]


def _measure_ends(session: _Session) -> list[str]:
    rows = session.page.locator("section[aria-label='Measure'] .measure-end")
    return [(rows.nth(i).text_content() or "").strip() for i in range(rows.count())]


def _scene_labels(session: _Session) -> list[str]:
    """The measure tool's labels that are visible in the 3D view: end letters first."""
    found = session.page.locator(".label-layer .measure-mark, .label-layer .measure-tag")
    texts = [found.nth(i).inner_text() for i in range(found.count()) if found.nth(i).is_visible()]
    return sorted(texts, key=lambda text: (len(text) > 1, text))


def _wait_numbers(session: _Session, wanted: list[str]) -> None:
    session.wait_for(
        lambda: _measure_numbers(session) == wanted,
        f"the Measure card to read {wanted} (it reads {_measure_numbers(session)})",
    )


def _measure_pressed(session: _Session) -> str | None:
    button = session.page.get_by_role("button", name="Measure", exact=True)
    return button.get_attribute("aria-pressed")


def _step(session: _Session, key: str, time_us: int) -> None:
    """One sample forward or back with the arrow keys, and wait until it is drawn."""
    session.page.keyboard.press(key)
    session.wait_status(f"{SCENE_MEASURE} at {time_us} µs")


def test_measuring_two_boxes_reads_the_exact_distance_in_every_viewpoint(
    measuring: _Session,
) -> None:
    """T2 and R1: clicking two fixture boxes gives 6.50 m in 3D, 6.00 m on the ground and
    +2.50 m of height, the same in orbit, bird's-eye and chase, because the numbers come
    from world positions. The card states the unit and frame (R4) and names each end's agent."""
    page = measuring.page
    assert _measure_pressed(measuring) == "false"
    assert _measure_card(measuring) == ""
    for key, label in (("1", "Orbit"), ("2", "Bird's-eye"), ("3", "Chase")):
        page.keyboard.press(key)
        view = page.locator(f'button[aria-label="{label} viewpoint ({key})"]')
        measuring.wait_for(lambda v=view: v.get_attribute("aria-pressed") == "true", label)
        page.get_by_role("button", name="Measure", exact=True).click()
        assert _measure_pressed(measuring) == "true", label
        card = _measure_card(measuring)
        assert "Distances are in metres, world frame (ENU)." in card, card
        assert _measure_numbers(measuring) == NO_NUMBERS, label
        _click_world(measuring, BOX_A)
        measuring.wait_for(lambda: "car 7" in _measure_card(measuring), f"end A in {label}")
        assert _measure_numbers(measuring) == NO_NUMBERS, label  # one end is not a distance
        _click_world(measuring, BOX_B)
        _wait_numbers(measuring, ["6.50 m", "6.00 m", "+2.50 m"])
        assert _measure_ends(measuring) == [
            "End A: car 7 · Annotated by Vehicle 1",
            "End B: car 8 · Annotated by Vehicle 1",
        ], label
        # The scene shows a lettered marker per end and the 3D distance on the line.
        measuring.wait_for(
            lambda: _scene_labels(measuring) == ["A", "B", "6.50 m"], f"the line in {label}"
        )
        # A second press of the button clears the measurement and leaves measure mode.
        page.get_by_role("button", name="Measure", exact=True).click()
        assert _measure_pressed(measuring) == "false", label
        assert _measure_card(measuring) == "", label
        measuring.wait_for(lambda: _scene_labels(measuring) == [], f"the line to go in {label}")
    # Reversing the ends reverses the sign of the height difference only.
    page.keyboard.press("1")
    page.keyboard.press("m")
    _click_world(measuring, BOX_B)
    measuring.wait_for(lambda: "car 8" in _measure_card(measuring), "end A reversed")
    _click_world(measuring, BOX_A)
    _wait_numbers(measuring, ["6.50 m", "6.00 m", "−2.50 m"])


def test_a_click_selects_as_before_and_measure_mode_leaves_the_selection_alone(
    measuring: _Session,
) -> None:
    """Selecting and measuring share one pick. Outside measure mode a click on a box selects
    it as it always did; in measure mode the same click picks an end and the Selected card
    keeps what it showed."""
    page = measuring.page
    title = page.locator("section[aria-label='Selected object'] .sel-title")
    assert title.count() == 0
    _click_world(measuring, BOX_A)
    measuring.wait_for(lambda: title.count() == 1 and title.text_content() == "Car7", "car 7")
    page.keyboard.press("m")
    _click_world(measuring, BOX_B)
    measuring.wait_for(lambda: "car 8" in _measure_card(measuring), "end A is car 8")
    assert title.text_content() == "Car7"  # measuring did not move the selection
    page.keyboard.press("m")
    assert _measure_card(measuring) == ""
    _click_world(measuring, BOX_B)
    measuring.wait_for(lambda: title.text_content() == "Car8", "car 8 selected")


# Camera view. Its own scene and server: two vehicles whose front cameras look along +x.
SCENE_THROUGH = "Through-000"
THROUGH_CAR_7 = (20.0, 0.0, 1.5)  # 20 m in front of the camera of `ego`
THROUGH_CAR_8 = (36.0, 8.0, 1.5)  # 22 m in front of the camera of `other`


def _through_scene() -> Scene:
    """A camera's pick plane is 12 m in front of it, 23.04 m wide and 12.96 m high. `ego`'s eye
    is at (0, 0, 1.5), so its plane is at x = 12 and car 7 (x from 18 to 22) is behind it.
    `other`'s eye is at (14, 8, 1.5), past that plane; its own is at x = 26 (y from -3.52 to
    19.52) and car 8 (x from 34 to 38) is behind it."""
    times = (0, 100_000)
    mount = SE3.from_rpy_deg(-90.0, 0.0, -90.0).translation(0.0, 0.0, 1.5)  # +z looks along +x
    places = {"ego": SE3.identity(), "other": SE3.identity().translation(14.0, 8.0, 0.0)}

    def camera(agent_id: str) -> Sensor:
        size = (1920, 1080)
        lens = (1000.0, 1000.0, 960.0, 540.0)
        return Sensor("front", agent_id, Modality.CAMERA, mount, *size, *lens)

    def car(time_us: int, track: str, center: tuple[float, float, float]) -> Annotation:
        size = (4.0, 2.0, 1.6)
        pose = SE3.identity()
        return Annotation("ego", time_us, track, "car", center, size, pose, None, BoxFrame.WORLD)

    return Scene(
        schema_version=SCHEMA_VERSION,
        scene_id=SCENE_THROUGH,
        world_frame="ENU",
        clock=Clock("us", "camera view fixture, 10 Hz"),
        agents=display_names(
            tuple(
                Agent(name, AgentType.VEHICLE, tuple(StampedPose(t, pose) for t in times))
                for name, pose in places.items()
            )
        ),
        sensors=tuple(camera(name) for name in places),
        annotations=tuple(
            car(t, track, center)
            for t in times
            for track, center in (("7", THROUGH_CAR_7), ("8", THROUGH_CAR_8))
        ),
        objects=(),
    )


@pytest.fixture
def through(browser: Browser, tmp_path: Path) -> Iterator[_Session]:
    """A page on the two-camera scene. Reduced motion, as in `measuring`."""
    scenes = tmp_path / "scenes"
    write_scene(_through_scene(), scenes / SCENE_THROUGH)
    (scenes / SCENE_THROUGH / "COMPLETE.json").write_text("{}\n", encoding="utf-8")
    for viewer in _serve_scenes(scenes, SCENE_THROUGH):
        page = browser.new_page(viewport={"width": 1400, "height": 900}, reduced_motion="reduce")
        try:
            session = _Session(page, viewer.url)
            page.goto(f"{session.base}/#/viewer", wait_until="networkidle")
            session.wait_status(f"{SCENE_THROUGH} at 0 µs")
            yield session
            assert session.errors == [], session.errors
        finally:
            page.close()


def test_a_box_beyond_the_cameras_own_frustum_is_selected_in_the_camera_view(
    through: _Session,
) -> None:
    """In the Camera viewpoint the eye stands in that camera's frustum, whose plane fills the
    view 12 m ahead. A click selects the box behind it and leaves the Frustum images choice
    alone; another camera's frustum still takes clicks, and after a switch to that camera its
    own frustum is the one left out."""
    page = through.page
    title = page.locator("section[aria-label='Selected object'] .sel-title")

    def selected(text: str) -> bool:
        return title.count() == 1 and title.text_content() == text

    def images() -> tuple[object, object]:
        stored = _stored_view(through)
        return stored.get("frustumImages"), stored.get("frustumImageCameras")

    page.keyboard.press("5")
    view = page.locator("button[aria-label='Camera viewpoint (5)']")
    through.wait_for(lambda: view.get_attribute("aria-pressed") == "true", "the Camera viewpoint")
    before = images()
    assert before[0] is False, before
    ahead = _on_screen(through, THROUGH_CAR_7)
    _click_world(through, THROUGH_CAR_7)
    through.wait_for(lambda: selected("Car7"), "car 7 selected")
    assert images() == before

    # A free part of the other camera's plane: the ray crosses ego's own plane at
    # (12, 2.3, 2.2) and passes beside car 7.
    _click_world(through, (26.0, 5.0, 3.0))
    through.wait_for(lambda: images() == (True, ["other/front"]), "the other camera's image alone")

    # Through the other camera car 8 is straight ahead, where car 7 was, behind its plane.
    _set_hash(page, f"scene={SCENE_THROUGH}&viewpoint=camera&camera=other%2Ffront")
    through.wait_for(
        lambda: _on_screen(through, THROUGH_CAR_8) == pytest.approx(ahead, abs=1.0),
        "the view through the other camera",
    )
    _click_world(through, THROUGH_CAR_8)
    through.wait_for(lambda: selected("Car8"), "car 8 selected")
    assert images() == (True, ["other/front"])


def test_a_measurement_follows_two_tracks_and_clears_without_one(measuring: _Session) -> None:
    """T3: two tracked boxes are followed across a time change (new numbers at the next
    sample, a gap where a track has no box, back again); a measurement with an end that has
    no track (a box without a track id, or a lidar point) is cleared when the time changes,
    and the card says which end and why, before and after."""
    page = measuring.page
    page.keyboard.press("m")
    _click_world(measuring, BOX_A)
    measuring.wait_for(lambda: "car 7" in _measure_card(measuring), "end A")
    _click_world(measuring, BOX_B)
    _wait_numbers(measuring, ["6.50 m", "6.00 m", "+2.50 m"])
    follows = "Both ends are tracked boxes, so the measurement follows them as the time changes."
    assert follows in _measure_card(measuring)
    _step(measuring, "ArrowRight", 100_000)
    _wait_numbers(measuring, ["13.00 m", "12.00 m", "+5.00 m"])
    assert follows in _measure_card(measuring)
    _step(measuring, "ArrowRight", 200_000)  # track 8 has no box here
    _wait_numbers(measuring, NO_NUMBERS)
    gap = "End B (car 8) has no box at this sample. The numbers return when it does."
    assert gap in _measure_card(measuring)
    _step(measuring, "ArrowLeft", 100_000)
    _wait_numbers(measuring, ["13.00 m", "12.00 m", "+5.00 m"])
    _step(measuring, "ArrowLeft", 0)
    _wait_numbers(measuring, ["6.50 m", "6.00 m", "+2.50 m"])

    # A box without a track id as end B: fixed to this sample, and the card says so.
    _click_world(measuring, BOX_A)  # a third pick starts a new measurement
    _wait_numbers(measuring, NO_NUMBERS)
    _click_world(measuring, CONE)
    _wait_numbers(measuring, ["5.58 m", "5.57 m", "−0.25 m"])
    card = _measure_card(measuring)
    assert (
        "Fixed to this sample: it is cleared when the time changes, "
        "because end B (cone) has no track." in card
    ), card
    _step(measuring, "ArrowRight", 100_000)
    cleared = "Measurement cleared because the time changed: end B (cone) has no track to follow."
    measuring.wait_for(lambda: cleared in _measure_card(measuring), "the cleared note")
    assert _measure_numbers(measuring) == NO_NUMBERS
    assert _measure_ends(measuring) == ["End A: not picked yet", "End B: not picked yet"]
    assert _measure_pressed(measuring) == "true"  # still measuring: the next click is end A
    measuring.wait_for(lambda: _scene_labels(measuring) == [], "the markers to leave the scene")

    # A lidar point (picked 6 px beside where it is drawn) is an end without a track too.
    _step(measuring, "ArrowLeft", 0)
    _click_world(measuring, LIDAR_POINT, dx=6.0)
    measuring.wait_for(lambda: "lidar point" in _measure_card(measuring), "the point end")
    assert cleared not in _measure_card(measuring)  # a new pick removes the note
    _click_world(measuring, BOX_A)
    _wait_numbers(measuring, ["7.11 m", "7.09 m", "+0.50 m"])
    assert _measure_ends(measuring) == [
        "End A: lidar point · Lidar of Vehicle 1",
        "End B: car 7 · Annotated by Vehicle 1",
    ]
    _step(measuring, "ArrowRight", 100_000)
    note = "Measurement cleared because the time changed: end A (lidar point) has no track"
    measuring.wait_for(lambda: note in _measure_card(measuring), "the point's cleared note")
    assert _measure_numbers(measuring) == NO_NUMBERS


def test_escape_clears_the_measurement_before_anything_else_but_full_screen(
    measuring: _Session,
) -> None:
    """T4 and the Esc order: full screen keeps the first Esc; the next clears the
    measurement; the next leaves measure mode; only then does Esc close the split camera."""
    page = measuring.page
    page.locator(".cam-thumb[data-camera='vehicle/front']").click()
    measuring.wait_for(lambda: page.locator(".camera-split").count() == 1, "the split view")
    page.keyboard.press("m")
    _click_world(measuring, BOX_A)
    measuring.wait_for(lambda: "car 7" in _measure_card(measuring), "end A")
    _click_world(measuring, BOX_B)
    _wait_numbers(measuring, ["6.50 m", "6.00 m", "+2.50 m"])

    page.keyboard.press("f")
    assert _is_fullscreen(page)
    page.keyboard.press("Escape")  # 1: full screen only
    assert not _is_fullscreen(page)
    _wait_numbers(measuring, ["6.50 m", "6.00 m", "+2.50 m"])
    assert page.locator(".camera-split").count() == 1

    page.keyboard.press("Escape")  # 2: the measurement
    _wait_numbers(measuring, NO_NUMBERS)
    assert _measure_ends(measuring) == ["End A: not picked yet", "End B: not picked yet"]
    assert _measure_pressed(measuring) == "true"
    assert page.locator(".camera-split").count() == 1

    page.keyboard.press("Escape")  # 3: measure mode
    measuring.wait_for(lambda: _measure_pressed(measuring) == "false", "measure mode to end")
    assert _measure_card(measuring) == ""
    assert page.locator(".camera-split").count() == 1

    page.keyboard.press("Escape")  # 4: the split camera, as before
    measuring.wait_for(lambda: page.locator(".camera-split").count() == 0, "the split to close")

    # With one end only, Esc clears it as well.
    page.keyboard.press("m")
    _click_world(measuring, BOX_A)
    measuring.wait_for(lambda: "car 7" in _measure_card(measuring), "end A again")
    page.keyboard.press("Escape")
    measuring.wait_for(lambda: "car 7" not in _measure_card(measuring), "end A to clear")
    assert _measure_pressed(measuring) == "true"


def test_measuring_with_the_keyboard_only(measuring: _Session) -> None:
    """R3: M turns measure mode on and puts focus in the 3D view; Tab steps through the
    boxes in view in a fixed order (by agent, tracked boxes by track id, then the rest) and
    Enter picks. The cycle has two ends: Shift+Tab with nothing offered and Tab after the
    last box move focus on as they do anywhere else, with the measurement kept, so Clear on
    the card is reached and pressed with the keyboard. No pointer is used."""
    page = measuring.page
    focused = "() => document.activeElement?.classList.contains('viewer-canvas') ?? false"
    assert not page.evaluate(focused)
    page.keyboard.press("m")
    measuring.wait_for(lambda: _measure_pressed(measuring) == "true", "measure mode")
    assert page.evaluate(focused)
    hint = page.locator(".viewer-canvas").get_attribute("aria-describedby")
    assert hint == "measure-hint" and page.locator(f"#{hint}").count() == 1
    page.keyboard.press("Shift+Tab")  # nothing is offered: not the tool's, focus moves back
    assert not page.evaluate(focused)
    page.keyboard.press("Tab")  # and forward again, into the 3D view
    assert page.evaluate(focused)

    def offered(text: str) -> None:
        measuring.wait_for(lambda: text in _measure_card(measuring), text)
        assert page.evaluate(focused), "Tab must not move focus while it steps through boxes"

    def no_offer(why: str) -> None:
        measuring.wait_for(lambda: "in view:" not in _measure_card(measuring), why)

    page.keyboard.press("Tab")
    offered("Box 1 of 3 in view: car 7, Vehicle 1. Press Enter to pick it.")
    measuring.wait_for(
        lambda: _scene_labels(measuring) == ["Enter picks this box"], "the Tab outline's label"
    )
    # Enter only picks while the 3D view has focus, so the offer goes when focus does.
    page.locator("#scene-id").focus()
    no_offer("the offer to go when focus leaves the 3D view")
    measuring.wait_for(lambda: _scene_labels(measuring) == [], "the outline's label to go")
    page.locator(".viewer-canvas").focus()
    page.keyboard.press("Tab")
    offered("Box 1 of 3 in view: car 7, Vehicle 1. Press Enter to pick it.")
    page.keyboard.press("Enter")
    measuring.wait_for(lambda: _measure_ends(measuring)[0].startswith("End A: car 7"), "end A")
    page.keyboard.press("Tab")
    offered("Box 2 of 3 in view: car 8, Vehicle 1.")
    page.keyboard.press("Tab")
    offered("Box 3 of 3 in view: cone, Vehicle 1.")
    page.keyboard.press("Shift+Tab")  # and back
    offered("Box 2 of 3 in view: car 8, Vehicle 1.")
    page.keyboard.press("Enter")
    wanted = ["6.50 m", "6.00 m", "+2.50 m"]
    _wait_numbers(measuring, wanted)
    assert _measure_ends(measuring) == [
        "End A: car 7 · Annotated by Vehicle 1",
        "End B: car 8 · Annotated by Vehicle 1",
    ]
    # The arrow keys still step through time, and the tracked measurement follows. The box on
    # offer belonged to the sample before, so it is no longer on offer.
    _step(measuring, "ArrowRight", 100_000)
    _wait_numbers(measuring, ["13.00 m", "12.00 m", "+5.00 m"])
    no_offer("the offer to go with its sample")
    _step(measuring, "ArrowLeft", 0)
    _wait_numbers(measuring, wanted)

    # Tab walks through the boxes once and then on: focus leaves the 3D view, the offer goes
    # and the measurement stays.
    for box in (1, 2, 3):
        page.keyboard.press("Tab")
        offered(f"Box {box} of 3 in view:")
    page.keyboard.press("Tab")
    measuring.wait_for(lambda: not page.evaluate(focused), "focus to leave the 3D view")
    no_offer("the offer to go at the end of the cycle")
    assert _measure_numbers(measuring) == wanted
    assert _measure_pressed(measuring) == "true"

    # So Clear is reached with Tab alone. Enter presses it; focus returns to the 3D view
    # (the button leaves with the measurement) and measure mode stays on.
    on_clear = (
        "() => document.activeElement?.textContent === 'Clear'"
        " && document.activeElement.closest(\"section[aria-label='Measure']\") !== null"
    )
    presses = 0
    while not page.evaluate(on_clear) and presses < 400:
        page.keyboard.press("Tab")
        presses += 1
    assert page.evaluate(on_clear), f"{presses} presses of Tab never reached Clear on the card"
    assert _measure_numbers(measuring) == wanted  # walking the controls changed nothing
    page.keyboard.press("Enter")
    _wait_numbers(measuring, NO_NUMBERS)
    assert _measure_ends(measuring) == ["End A: not picked yet", "End B: not picked yet"]
    assert _measure_pressed(measuring) == "true"
    measuring.wait_for(lambda: bool(page.evaluate(focused)), "focus to return to the 3D view")

    page.keyboard.press("Escape")  # nothing to clear: leaves measure mode
    measuring.wait_for(lambda: _measure_pressed(measuring) == "false", "measure mode to end")
    assert page.locator(".viewer-canvas").get_attribute("aria-describedby") is None
    assert page.evaluate(focused)
    page.keyboard.press("Tab")  # no longer ours: focus moves on
    assert not page.evaluate(focused)


def test_escape_and_m_belong_to_an_open_dialog_or_menu(measuring: _Session) -> None:
    """While the Export dialog or a menu is open, Esc closes that and the measurement stays,
    and M does not toggle measure mode behind it or take focus out of the dialog. Once
    nothing else is open, Esc is the tool's again."""
    page = measuring.page
    page.keyboard.press("m")
    _click_world(measuring, BOX_A)
    measuring.wait_for(lambda: "car 7" in _measure_card(measuring), "end A")
    _click_world(measuring, BOX_B)
    wanted = ["6.50 m", "6.00 m", "+2.50 m"]
    _wait_numbers(measuring, wanted)

    page.click(".top-actions button:has-text('Export')")
    dialog = page.locator("div[role='dialog'][aria-modal='true']")
    measuring.wait_for(lambda: dialog.count() == 1, "the Export dialog")
    dialog.get_by_role("button", name="Close", exact=True).focus()
    on_close = "() => document.activeElement?.textContent === 'Close'"
    assert page.evaluate(on_close)
    page.keyboard.press("m")  # behind a modal dialog: not the tool's
    assert _measure_pressed(measuring) == "true"
    assert _measure_numbers(measuring) == wanted
    assert page.evaluate(on_close), "M must not take focus out of the dialog"
    page.keyboard.press("Escape")  # closes the dialog, and only the dialog
    measuring.wait_for(lambda: dialog.count() == 0, "the Export dialog to close")
    assert _measure_numbers(measuring) == wanted
    assert _measure_pressed(measuring) == "true"

    page.locator("#scene-id").click()
    menu = page.locator("[role=listbox]")
    measuring.wait_for(lambda: menu.count() == 1, "the scene menu")
    page.keyboard.press("m")
    assert menu.count() == 1
    assert _measure_pressed(measuring) == "true"
    page.keyboard.press("Escape")  # closes the menu, and only the menu
    measuring.wait_for(lambda: menu.count() == 0, "the scene menu to close")
    assert _measure_numbers(measuring) == wanted
    assert _measure_pressed(measuring) == "true"

    page.keyboard.press("Escape")  # nothing else is open: this one clears the measurement
    _wait_numbers(measuring, NO_NUMBERS)
    assert _measure_pressed(measuring) == "true"


def test_m_is_ignored_while_typing_and_with_a_modifier_key(measuring: _Session) -> None:
    """M is a plain-key shortcut like the viewer's others: typing an m into a text field
    types it, and Ctrl+M, Alt+M and Meta+M are left to the browser and the system."""
    page = measuring.page
    page.evaluate("""() => {
        const input = document.createElement('input');
        input.id = 'measure-typing-input';
        document.body.appendChild(input);
        input.focus();
    }""")
    page.keyboard.type("mM")
    typed = page.evaluate("() => document.getElementById('measure-typing-input').value")
    assert typed == "mM"
    assert _measure_pressed(measuring) == "false"
    assert _measure_card(measuring) == ""
    page.evaluate("() => document.getElementById('measure-typing-input').remove()")
    page.locator(".viewer-canvas").focus()
    for chord in ("Control+m", "Alt+m", "Meta+m"):
        page.keyboard.press(chord)
        assert _measure_pressed(measuring) == "false", chord
    page.keyboard.press("m")  # the plain key, from the same place, turns it on
    measuring.wait_for(lambda: _measure_pressed(measuring) == "true", "measure mode")


def test_in_full_screen_the_stage_says_what_the_hidden_card_would(measuring: _Session) -> None:
    """Full screen hides the right panel and the Measure card with it. A line under the
    stage chips then carries the three numbers with their unit and frame and what a time
    change does, and when a measurement with an end that has no track is cleared by a time
    change, it says why. It overlaps none of the other chips."""
    page = measuring.page
    note = page.locator(".stage-chips .measure-stage-note")
    page.keyboard.press("m")
    _click_world(measuring, BOX_A)
    measuring.wait_for(lambda: "car 7" in _measure_card(measuring), "end A")
    _click_world(measuring, CONE)
    _wait_numbers(measuring, ["5.58 m", "5.57 m", "−0.25 m"])
    assert note.count() == 0  # the card is on screen: the stage does not repeat it

    page.keyboard.press("f")
    assert _is_fullscreen(page)
    assert not page.locator("section[aria-label='Measure']").is_visible()
    measuring.wait_for(lambda: note.count() == 1 and note.is_visible(), "the line on the stage")
    assert note.text_content() == (
        "3D distance 5.58 m, ground distance 5.57 m, height difference −0.25 m. "
        "Metres, world frame. "
        "Fixed to this sample: it is cleared when the time changes, "
        "because end B (cone) has no track."
    )
    _step(measuring, "ArrowRight", 100_000)
    cleared = "Measurement cleared because the time changed: end B (cone) has no track to follow."
    measuring.wait_for(lambda: note.text_content() == cleared, "the stage to say why it went")
    mine = note.bounding_box()
    assert mine is not None
    for chip in ("status-pill", "view-pill", "exit-pill", "frame-pill", "empty-pill"):
        found = page.locator(f".stage-chips .{chip}")
        other = found.bounding_box() if found.count() == 1 else None
        if other is None:
            continue  # this scene does not show that chip
        apart = (
            mine["x"] + mine["width"] <= other["x"]
            or other["x"] + other["width"] <= mine["x"]
            or mine["y"] + mine["height"] <= other["y"]
            or other["y"] + other["height"] <= mine["y"]
        )
        assert apart, f"the measure line {mine} overlaps .{chip} {other}"

    page.keyboard.press("Escape")  # full screen first; the line on the stage leaves with it
    assert not _is_fullscreen(page)
    measuring.wait_for(lambda: note.count() == 0, "the line on the stage to go")
    assert cleared in _measure_card(measuring)
    assert _measure_pressed(measuring) == "true"


def test_m_does_nothing_in_the_poster_viewer_of_the_landing_page(
    browser: Browser, measure_viewer_url: str
) -> None:
    """The landing page shows a viewer with no top bar and no panels. There is no Measure
    button and no card there, so the tool is off: M changes nothing and moves no focus."""
    page = browser.new_page(viewport={"width": 1400, "height": 900}, reduced_motion="reduce")
    try:
        page.add_init_script("window.__COPERCEIVE_TEST_ENV__ = true;")
        page.goto(f"{measure_viewer_url}/", wait_until="networkidle")
        canvas = page.locator(".viewer-poster .viewer-canvas")
        canvas.wait_for(state="attached", timeout=10_000)
        assert page.get_by_role("button", name="Measure", exact=True).count() == 0
        on_canvas = "() => document.activeElement?.classList.contains('viewer-canvas') ?? false"
        for key in ("m", "M"):
            page.keyboard.press(key)
            page.evaluate("() => new Promise((done) => requestAnimationFrame(() => done(null)))")
            assert canvas.get_attribute("class") == "viewer-canvas", key
            assert canvas.get_attribute("aria-describedby") is None, key
            assert not page.evaluate(on_canvas), key
        assert page.locator("section[aria-label='Measure']").count() == 0
    finally:
        page.close()


def test_a_pose_chart_changes_the_time_while_measuring_and_is_never_a_pick(
    measuring: _Session,
) -> None:
    """The measure tool together with "Pose over time". A click on a chart goes to that
    sample and is not taken as an end; a measurement between two tracked boxes follows that
    time change exactly as it follows the timeline; with a chart focused an arrow key is a
    time change too, Esc clears the measurement and leaves the focus on the chart, and M
    belongs to the section's Agent menu while that is open."""
    page = measuring.page
    card = page.locator(".pose-card")
    card.scroll_into_view_if_needed()
    card.get_by_role("button", name="Show").click()
    body = card.locator(".pose-body")
    measuring.wait_for(lambda: body.get_attribute("data-loaded") == "3", "every sample loaded")

    page.keyboard.press("m")
    _click_world(measuring, BOX_A)
    measuring.wait_for(lambda: "car 7" in _measure_card(measuring), "end A")
    _click_world(measuring, BOX_B)
    _wait_numbers(measuring, ["6.50 m", "6.00 m", "+2.50 m"])
    ends = _measure_ends(measuring)

    # A click on a chart at the second of the three samples: a time change, not a pick.
    page.mouse.click(*_pose_chart_x(measuring, "Speed over time", 1, 3))
    measuring.wait_status(f"{SCENE_MEASURE} at 100000 µs")
    _wait_numbers(measuring, ["13.00 m", "12.00 m", "+5.00 m"])
    assert _measure_ends(measuring) == ends
    assert _measure_pressed(measuring) == "true"

    # With a chart focused, an arrow key steps the time and the measurement follows.
    pitch = card.locator('[role=slider][aria-label="Pitch over time"]')
    pitch.focus()
    page.keyboard.press("ArrowLeft")
    measuring.wait_status(f"{SCENE_MEASURE} at 0 µs")
    _wait_numbers(measuring, ["6.50 m", "6.00 m", "+2.50 m"])
    on_chart = "() => document.activeElement?.getAttribute('aria-label') ?? ''"
    assert page.evaluate(on_chart) == "Pitch over time"

    # Esc clears the measurement, stays in measure mode and leaves the focus where it was.
    page.keyboard.press("Escape")
    _wait_numbers(measuring, NO_NUMBERS)
    assert _measure_ends(measuring) == ["End A: not picked yet", "End B: not picked yet"]
    assert _measure_pressed(measuring) == "true"
    assert page.evaluate(on_chart) == "Pitch over time"

    # An end without a track: End on a chart is a time change, so the measurement is cleared.
    _click_world(measuring, BOX_A)
    measuring.wait_for(lambda: "car 7" in _measure_card(measuring), "end A again")
    _click_world(measuring, CONE)
    _wait_numbers(measuring, ["5.58 m", "5.57 m", "−0.25 m"])
    pitch.focus()
    page.keyboard.press("End")
    measuring.wait_status(f"{SCENE_MEASURE} at 200000 µs")
    cleared = "Measurement cleared because the time changed: end B (cone) has no track to follow."
    measuring.wait_for(lambda: cleared in _measure_card(measuring), "the cleared note")
    assert _measure_numbers(measuring) == NO_NUMBERS

    # While the Agent menu is open, M and Esc belong to it.
    page.locator("#pose-agent").click()
    measuring.wait_for(lambda: page.locator("[role=listbox]").count() == 1, "the Agent menu")
    page.keyboard.press("m")
    assert _measure_pressed(measuring) == "true"
    page.keyboard.press("Escape")
    measuring.wait_for(lambda: page.locator("[role=listbox]").count() == 0, "the menu to close")
    assert _measure_pressed(measuring) == "true"


def _hash(page: Page) -> str:
    return cast(str, page.evaluate("window.location.hash"))


def _set_hash(page: Page, query: str) -> None:
    """Change the hash of the open page, as a link, the desktop app or a list does."""
    page.evaluate("(hash) => { window.location.hash = hash; }", f"#/viewer?{query}")


def test_a_link_opens_the_viewer_at_its_sample_run_output_and_compared_run(
    browser: Browser, noise_viewer_url: str
) -> None:
    """`#/viewer?scene=…&time_us=…&predictions=…&output=…&compare=…` opens the page on
    that sample with that run, that output of it and that compared run, none of which is
    the default. The hash then names the place shown, so a reload opens it again."""
    page = browser.new_page(viewport={"width": 1400, "height": 900})
    session = _Session(page, noise_viewer_url)
    place = (
        f"scene={SCENE_FULL}&time_us=200000&predictions={NOISE_RUN}"
        "&output=vehicle%7Cfused&compare=synthetic"
    )
    run = page.locator("#prediction-run")
    output = page.locator("#prediction-output")
    compare = page.locator("#prediction-compare")

    def at_the_place(visit: str) -> None:
        session.wait_status(f"{SCENE_FULL} at 200000 µs")
        assert session.slider("aria-valuenow") == 4, visit  # the fifth of seven pose times
        session.wait_for(
            lambda: run.count() == 1 and run.inner_text().strip() == NOISE_RUN, f"run, {visit}"
        )
        session.wait_for(
            lambda: output.inner_text().strip() == "vehicle · fused", f"the output, {visit}"
        )
        session.wait_for(
            lambda: compare.inner_text().strip() == "B: synthetic", f"the compared run, {visit}"
        )
        assert "No sample" not in session.status(), visit
        session.wait_for(lambda: _hash(page) == f"#/viewer?{place}", f"the hash, {visit}")

    try:
        page.goto(f"{noise_viewer_url}/#/viewer?{place}", wait_until="networkidle")
        at_the_place("from the link")
        page.reload(wait_until="networkidle")
        at_the_place("after a reload")
        assert session.errors == [], session.errors
    finally:
        page.close()


def test_the_hash_moves_an_open_viewer_and_follows_what_is_shown(
    browser: Browser, noise_viewer_url: str
) -> None:
    """Changing the hash while the viewer is open moves the playhead and chooses the run
    without a reload: the nearest sample for a time that is none (said in the status line),
    a sample in another scene's last seconds, plain words for a run, an output and a scene
    that are not there. The hash follows the place shown by replacing the history entry, and
    names no time while playing."""
    page = browser.new_page(viewport={"width": 1400, "height": 900})
    session = _Session(page, noise_viewer_url)
    try:
        session.open()
        run = page.locator("#prediction-run")
        session.wait_for(
            lambda: run.count() == 1 and run.inner_text().strip() == "synthetic", "the default run"
        )
        page.evaluate("window.__SAME_PAGE__ = true")

        # A time between two samples and another run, for the scene shown.
        _set_hash(page, f"time_us=170000&predictions={NOISE_RUN}")
        session.wait_status(f"{SCENE_FULL} at 160000 µs")
        session.wait_status("No sample at 170000 µs: showing the nearest one, 160000 µs.")
        assert session.slider("aria-valuenow") == 3
        session.wait_for(lambda: run.inner_text().strip() == NOISE_RUN, "the run of the hash")
        shown = (
            f"#/viewer?scene={SCENE_FULL}&time_us=160000&predictions={NOISE_RUN}"
            "&output=vehicle%7Csingle"
        )
        session.wait_for(lambda: _hash(page) == shown, "the hash to name the place shown")

        # A step is followed by replacing the entry, and the note is for the sample left.
        entries = page.evaluate("window.history.length")
        page.keyboard.press("ArrowRight")
        session.wait_status(f"{SCENE_FULL} at 200000 µs")
        session.wait_for(lambda: "time_us=200000" in _hash(page), "the hash to follow a step")
        assert "No sample" not in session.status()
        assert page.evaluate("window.history.length") == entries

        # A run and an output this scene does not have: said, and the run shown stays.
        _set_hash(page, "predictions=no-such-run&output=uav%7Cfused")
        session.wait_status(
            f"Run no-such-run has no predictions for this scene; showing {NOISE_RUN}. "
            f"Run {NOISE_RUN} has no output uav|fused for this scene."
        )
        assert run.inner_text().strip() == NOISE_RUN
        assert session.slider("aria-valuenow") == 4
        session.wait_for(lambda: "no-such-run" not in _hash(page), "the hash to drop the run")

        # These sentences are about the run, not about a sample: they stay through a step
        # and through playback (a place without a time does not pause), and end when the
        # user chooses in the Predictions menus.
        no_run = f"Run no-such-run has no predictions for this scene; showing {NOISE_RUN}."
        page.keyboard.press("ArrowLeft")
        session.wait_status(f"{SCENE_FULL} at 160000 µs")
        assert no_run in session.status()
        page.locator("button[aria-label=Play]").click()
        pause = page.locator("button[aria-label=Pause]")
        session.wait_for(lambda: pause.count() == 1, "playback to start")
        _set_hash(page, "predictions=no-such-run")
        session.wait_for(
            lambda: no_run in session.status() and "has no output" not in session.status(),
            "the sentence of the new place alone",
        )
        page.wait_for_timeout(600)  # six sample gaps and more: the sentence outlives the sample
        assert no_run in session.status()
        assert pause.count() == 1
        pause.click()
        session.wait_for(lambda: page.locator("button[aria-label=Play]").count() == 1, "the pause")
        assert no_run in session.status()
        run.click()
        page.get_by_role("option", name="synthetic", exact=True).click()
        session.wait_for(lambda: run.inner_text().strip() == "synthetic", "the menu's run")
        session.wait_for(lambda: "no-such-run" not in session.status(), "the sentence to end")

        # Another scene, at a sample in its last two seconds (a saved playhead restarts there).
        _set_hash(page, f"scene={SCENE_BARE}&time_us=2000000")
        session.wait_status(f"{SCENE_BARE} at 2000000 µs")
        assert session.slider("aria-valuenow") == 20
        bare = f"#/viewer?scene={SCENE_BARE}"
        session.wait_for(lambda: _hash(page) == f"{bare}&time_us=2000000", "the other scene's hash")

        # Playing: the hash names no time. Asking for the place the hash already names (what
        # goToViewLocation does then) pauses on it.
        page.locator("button[aria-label=Play]").click()
        session.wait_for(lambda: _hash(page) == bare, "the hash without a time while playing")
        page.evaluate(
            f"""() => {{
                window.history.replaceState(null, '', '{bare}&time_us=500000');
                window.dispatchEvent(new Event('coperceive-view-location'));
            }}"""
        )
        session.wait_status(f"{SCENE_BARE} at 500000 µs")
        session.wait_for(
            lambda: page.locator("button[aria-label=Play]").count() == 1, "playback to pause"
        )
        assert session.slider("aria-valuenow") == 5

        # Values that fail their rule are dropped and the rest applies; a scene the library
        # does not have is said and nothing else changes.
        _set_hash(page, "time_us=1e3&time_us=700000")
        page.wait_for_timeout(300)
        assert session.slider("aria-valuenow") == 5  # neither a number nor a single value
        _set_hash(page, "scene=a%2Fb&time_us=700000")
        session.wait_status(f"{SCENE_BARE} at 700000 µs")
        _set_hash(page, "scene=Town99-999&time_us=0")
        session.wait_status("Scene Town99-999 is not in this library.")
        assert f"{SCENE_BARE} at 700000 µs" in session.status()
        assert page.evaluate("window.__SAME_PAGE__") is True
        assert session.errors == [], session.errors
    finally:
        page.close()


LATE_SCENE = "Town08-001"  # written into the library while the page is open


def test_a_link_to_a_scene_that_is_listed_later_waits_and_then_opens_its_place(
    browser: Browser, noise_viewer_url: str, tmp_path: Path
) -> None:
    """A link can name a scene the library does not list yet (a scene that is still being
    prepared). The page opens on the first scene and says so, the place's run is not
    applied to that scene, and when the scene is listed the viewer opens it on the link's
    sample with the link's run, which is not that scene's default run."""
    page = browser.new_page(viewport={"width": 1400, "height": 900})
    session = _Session(page, noise_viewer_url)
    place = f"scene={LATE_SCENE}&time_us=2500000&predictions=late-b"
    waiting = (
        f"Scene {LATE_SCENE} is not in this library. "
        "If it is being prepared, it opens here when it is ready."
    )
    run = page.locator("#prediction-run")
    try:
        page.goto(f"{noise_viewer_url}/#/viewer?{place}", wait_until="networkidle")
        session.wait_status(SCENE_FULL)
        session.wait_status(waiting)
        session.wait_for(
            lambda: run.count() == 1 and run.inner_text().strip() == "synthetic",
            "the first scene's own run",
        )
        # While the place waits, the address names what is shown, and the sentence stays.
        session.wait_for(
            lambda: _hash(page).startswith(f"#/viewer?scene={SCENE_FULL}&"), "the hash shown"
        )
        page.keyboard.press("ArrowRight")
        session.wait_for(lambda: session.slider("aria-valuenow") == 1, "a step")
        assert waiting in session.status()

        # The scene arrives with two evaluated runs; the dataset view reports it ready.
        scenes, predictions = tmp_path / "scenes", tmp_path / "predictions"
        late = replace(_bare_scene(), scene_id=LATE_SCENE)
        write_scene(late, scenes / LATE_SCENE)
        (scenes / LATE_SCENE / "COMPLETE.json").write_text("{}\n", encoding="utf-8")
        meta, boxes = synthetic_predictions(late)
        for run_id in ("late-a", "late-b"):
            write_run(predictions, run_id, replace(meta, run_id=run_id), boxes)
            report = evaluate_run(
                scenes, predictions, run_id, DEFAULT_CONFIG, created_utc="2026-10-17T00:00:00Z"
            )
            assert report.evaluated == (LATE_SCENE,), report
        page.evaluate(
            """(scene) => window.dispatchEvent(new CustomEvent(
                'coperceive-dataset-scene-statuses', {detail: {statuses: {[scene]: 'ready'}}}
            ))""",
            LATE_SCENE,
        )
        session.wait_status(f"{LATE_SCENE} at 2500000 µs")
        assert session.slider("aria-valuenow") == 25
        session.wait_for(lambda: run.inner_text().strip() == "late-b", "the run of the link")
        assert "not in this library" not in session.status()
        session.wait_for(
            lambda: _hash(page) == f"#/viewer?{place}&output=vehicle%7Csingle",
            "the hash to name the place",
        )
        assert session.errors == [], session.errors
    finally:
        page.close()


def test_the_landing_page_preview_ignores_a_place_in_the_address(
    browser: Browser, viewer_url: str
) -> None:
    """The preview on the landing page is not the viewer: a scene and a time in the address
    do not choose what it shows, a change of the address does not move it, and it never
    writes the address."""
    page = browser.new_page(viewport={"width": 1400, "height": 900})
    session = _Session(page, viewer_url)

    def scene_requests(scene_id: str) -> list[str]:
        return [url for url in session.requests if f"/api/scenes/{scene_id}" in url]

    try:
        page.goto(f"{viewer_url}/#/?scene={SCENE_BARE}&time_us=2000000", wait_until="load")
        page.wait_for_selector(".hero .viewer-poster", timeout=30000)
        session.wait_for(
            lambda: len(scene_requests(SCENE_FULL)) > 1, "the preview to open the first scene"
        )
        changed = f"#/?scene={SCENE_BARE}&time_us=1000000"
        page.evaluate("(hash) => { window.location.hash = hash; }", changed)
        page.wait_for_timeout(600)  # longer than the 400 ms after which a viewer writes its hash
        assert _hash(page) == changed
        assert page.locator(".hero .viewer-poster").count() == 1
        assert scene_requests(SCENE_BARE) == []
        assert session.errors == [], session.errors
    finally:
        page.close()


def test_a_place_in_the_address_is_a_time_change_for_a_measurement(measuring: _Session) -> None:
    """A place asked for through the address changes the time as a step does, so the measure
    tool's rule holds for it too: a measurement between two tracked boxes follows them to
    the place's sample, one with an end that has no track is cleared and the card says why,
    and measure mode stays on."""
    page = measuring.page
    page.keyboard.press("m")
    _click_world(measuring, BOX_A)
    measuring.wait_for(lambda: "car 7" in _measure_card(measuring), "end A")
    _click_world(measuring, BOX_B)
    _wait_numbers(measuring, ["6.50 m", "6.00 m", "+2.50 m"])
    _set_hash(page, "time_us=100000")
    measuring.wait_status(f"{SCENE_MEASURE} at 100000 µs")
    _wait_numbers(measuring, ["13.00 m", "12.00 m", "+5.00 m"])
    _set_hash(page, f"scene={SCENE_MEASURE}&time_us=0")
    measuring.wait_status(f"{SCENE_MEASURE} at 0 µs")
    _wait_numbers(measuring, ["6.50 m", "6.00 m", "+2.50 m"])
    assert _measure_pressed(measuring) == "true"

    _click_world(measuring, BOX_A)  # a third pick starts a new measurement
    _wait_numbers(measuring, NO_NUMBERS)
    _click_world(measuring, CONE)
    _wait_numbers(measuring, ["5.58 m", "5.57 m", "−0.25 m"])
    _set_hash(page, "time_us=100000")
    cleared = "Measurement cleared because the time changed: end B (cone) has no track to follow."
    measuring.wait_for(lambda: cleared in _measure_card(measuring), "the cleared note")
    assert _measure_numbers(measuring) == NO_NUMBERS
    assert _measure_pressed(measuring) == "true"  # still measuring, as after a step


def _hold_summary(page: Page, scene_id: str) -> list[Route]:
    """Hold back the answer to a scene's summary request, so that "the scene is still
    loading" lasts as long as a test needs. Returns the held requests, to let go."""
    held: list[Route] = []

    def hold(route: Route) -> None:
        held.append(route)

    page.route(f"**/api/scenes/{scene_id}", hold)
    return held


def test_a_place_for_the_scene_just_left_lands_on_its_time_while_another_scene_loads(
    browser: Browser, noise_viewer_url: str
) -> None:
    """A place can name the scene the viewer is leaving: another scene was asked for and
    has not loaded yet (Back, pressed at once). The scene is read again, and the place
    lands on that read: its time first, then its run. It must not land on the samples
    still shown and then be put back on the first sample when the read arrives."""
    page = browser.new_page(viewport={"width": 1400, "height": 900})
    session = _Session(page, noise_viewer_url)
    try:
        session.open()
        run = page.locator("#prediction-run")
        session.wait_for(
            lambda: run.count() == 1 and run.inner_text().strip() == "synthetic", "the default run"
        )
        held = _hold_summary(page, SCENE_BARE)
        _set_hash(page, f"scene={SCENE_BARE}")
        session.wait_for(lambda: len(held) == 1, "the other scene's summary to be asked for")
        _set_hash(page, f"scene={SCENE_FULL}&time_us=200000&predictions={NOISE_RUN}")
        session.wait_for(lambda: run.inner_text().strip() == NOISE_RUN, "the run of the place")
        session.wait_status(f"{SCENE_FULL} at 200000 µs")
        page.wait_for_timeout(500)  # the scene's second read has long arrived
        assert session.slider("aria-valuenow") == 4
        assert f"{SCENE_FULL} at 200000 µs" in session.status()
        assert page.locator("button[aria-label=Play]").count() == 1
        assert session.errors == [], session.errors
    finally:
        page.close()


def test_a_place_asked_for_while_the_next_scene_loads_opens_paused_on_its_sample(
    browser: Browser, viewer_url: str
) -> None:
    """With "continue to the next scene automatically" on, the next scene plays from its
    first sample once it has loaded. A place with a time that arrives while it loads is a
    seek and wins: the scene opens paused on the place's sample."""
    page = browser.new_page(viewport={"width": 1400, "height": 900})
    session = _Session(page, viewer_url)
    try:
        session.open()
        page.evaluate(
            "window.dispatchEvent(new CustomEvent('coperceive-auto-next-scene', {detail: true}))"
        )
        held = _hold_summary(page, SCENE_BARE)
        _play_once(session, SCENE_FULL)
        session.wait_for(lambda: len(held) == 1, "the next scene's summary to be asked for")
        # Resolves after the viewer's own listeners have seen the change of the address.
        page.evaluate(
            """(hash) => new Promise((done) => {
                window.addEventListener('hashchange', () => done(null), {once: true});
                window.location.hash = hash;
            })""",
            f"#/viewer?scene={SCENE_BARE}&time_us=2000000",
        )
        held[0].continue_()
        session.wait_status(f"{SCENE_BARE} at 2000000 µs")
        page.wait_for_timeout(500)  # five sample gaps: playback from the start would show
        assert page.locator("button[aria-label=Pause]").count() == 0
        assert page.locator("button[aria-label=Play]").count() == 1
        assert session.slider("aria-valuenow") == 20
        assert f"{SCENE_BARE} at 2000000 µs" in session.status()
        assert session.errors == [], session.errors
    finally:
        page.close()


# "What agents send". The expected sizes come from the fixture itself: a stored sweep takes
# 16 bytes a point, a box one 46-byte record (cx cy cz l w h qw qx qy qz score as float32,
# then a uint16 class index), and the boxes of a run are its "single" output. A pose without
# a box is 0 bytes only at a time the run has a single row of some agent, and missing
# otherwise.
PAYLOAD_RECORD = struct.calcsize("<11fH")
PAYLOAD_COLUMNS = (
    "scene_id,sample,time_us,agent_id,kind,bytes,items,sweeps,boxes_from,note,features_from,bits"
)


def _payload_body(session: _Session, scene_id: str, run_id: str | None) -> dict[str, Any]:
    """The route's body, read outside the page's own state."""
    query = "" if run_id is None else f"?run_id={run_id}"
    found: object = session.page.evaluate(
        "async (url) => (await fetch(url)).json()",
        f"/api/scenes/{scene_id}/payload-sizes{query}",
    )
    assert isinstance(found, dict)
    return cast(dict[str, Any], found)


def _payload_cell(kind: str, size: int | None, count: int | None, sweeps: int | None) -> str:
    """A table cell as the page writes it: bytes with what they count, or a dash."""
    if size is None or count is None:
        return "—"
    if kind == "boxes":
        return f"{size:,} ({count} {'box' if count == 1 else 'boxes'})"
    swept = f"{sweeps} {'sweep' if sweeps == 1 else 'sweeps'}"
    return f"{size:,} ({count} {'point' if count == 1 else 'points'} in {swept})"


def test_what_agents_send_opens_on_request_reads_out_each_sample_and_exports_its_table(
    session: _Session, shots: Path
) -> None:
    """The side panel's "What agents send" on the cooperative scene with its evaluated run.
    Closed it asks for nothing. Open, the route's sizes equal the fixture's own (stored
    sweeps, the run's single boxes); the chart is a slider whose text read-out names every
    agent, an arrow key steps exactly one sample, the table holds the route's numbers and
    the CSV export has the documented columns. Both themes pass the axe checks."""
    page = session.page
    full = _full_scene()
    times = sorted({pose.time_us for agent in full.agents for pose in agent.poses})
    card = page.locator(".payload-card")
    card.scroll_into_view_if_needed()
    assert not [url for url in session.requests if "/payload-sizes" in url], "closed: no request"
    assert card.locator("[role=slider]").count() == 0

    run = page.locator("#prediction-run")
    session.wait_for(lambda: run.count() == 1, "the run list")
    card.get_by_role("button", name="Show").click()
    chart = card.locator("[role=slider]")
    session.wait_for(lambda: chart.count() == 1, "the chart")
    asked = [url for url in session.requests if "/payload-sizes" in url]
    assert asked == [f"/api/scenes/{SCENE_FULL}/payload-sizes?run_id=synthetic"], asked

    body = _payload_body(session, SCENE_FULL, "synthetic")
    agents = {row["agent_id"]: row for row in body["agents"]}
    stored = {(cloud.agent_id, cloud.time_us): len(cloud.xyz_i_f32) for cloud in full.point_clouds}
    _, boxes = synthetic_predictions(full)
    covered = {box.time_us for box in boxes if box.source == "single"}
    singles: dict[tuple[str, int], int] = {}
    for box in boxes:
        if box.source == "single":
            singles[(box.agent_id, box.time_us)] = singles.get((box.agent_id, box.time_us), 0) + 1
    for agent in full.agents:
        row = agents[agent.agent_id]
        assert row["raw_points"]["bytes"] == [stored.get((agent.agent_id, t)) for t in times]
        if agent.agent_id == "mast":  # no single output: missing, never zero
            assert row["boxes"]["bytes"] == [None] * len(times)
            continue
        posed = {pose.time_us for pose in agent.poses}
        expected = [
            singles.get((agent.agent_id, t), 0) * PAYLOAD_RECORD
            if t in posed and t in covered
            else None
            for t in times
        ]
        assert row["boxes"]["bytes"] == expected, agent.agent_id
    assert None in agents["uav"]["boxes"]["bytes"], "a posed sample the run never covered"

    # Keyboard: with the chart focused, one arrow key is one sample; End and Home jump.
    chart.focus()
    page.keyboard.press("End")
    session.wait_for(lambda: session.slider("aria-valuenow") == len(times) - 1, "End")
    page.keyboard.press("Home")
    session.wait_for(lambda: session.slider("aria-valuenow") == 0, "Home")
    page.keyboard.press("ArrowRight")
    page.keyboard.press("ArrowRight")
    session.wait_for(lambda: session.slider("aria-valuenow") == 2, "two steps forward")
    page.wait_for_timeout(250)
    assert session.slider("aria-valuenow") == 2, "the window key handler did not step again"
    lidar = times.index(100_000)
    assert lidar == 2
    no_sweep = "not measured: no lidar sweep of this agent is stored in the scene."
    points_text = (
        f"Raw points at 0.1 s, sample 3 of {len(times)}. Vehicle 1: 16 bytes, 1 point in 1 sweep. "
        f"Drone 1: {no_sweep} RSU 1: {no_sweep} Total of 1 measured agent: 16 bytes."
    )
    session.wait_for(lambda: chart.get_attribute("aria-valuenow") == "2", "the chart to follow")
    assert chart.get_attribute("aria-valuetext") == points_text
    assert card.locator(".payload-readout").inner_text() == points_text
    assert card.locator(".payload-scale").inner_text() == "Top of the chart: 16 bytes."
    # The vehicle has one sweep: every other sample gets a hollow mark under its column.
    gaps = card.locator(".payload-gaps path").get_attribute("d") or ""
    assert gaps.count("M") == len(times) - 1, gaps
    assert card.locator(".payload-gap-note").count() == 1
    assert page.locator("button[aria-label=Play]").count() == 1  # seeking never plays

    card.get_by_role("button", name="Boxes").click()
    assert chart.get_attribute("aria-label") == "Boxes sent per sample"
    assert card.locator(".payload-from").inner_text() == (
        "Boxes from run synthetic: each agent's own detections (source single)."
    )
    text = chart.get_attribute("aria-valuetext") or ""
    for agent_id, name in (("vehicle", "Vehicle 1"), ("uav", "Drone 1")):
        count = singles[(agent_id, 100_000)]
        assert f"{name}: {count * PAYLOAD_RECORD} bytes, {count} boxes." in text, text
    assert "RSU 1: not measured: run synthetic has no single boxes for this agent" in text

    card.get_by_role("button", name="Show table").click()
    rows = card.locator(".payload-table tbody tr")
    assert rows.count() == len(times)
    order = ["vehicle", "uav", "mast"]  # palette-slot order: vehicle, drone, RSU
    for index in range(len(times)):
        cells = rows.nth(index).locator("td")
        shown = [cells.nth(column + 1).inner_text() for column in range(len(order))]
        wanted = [
            _payload_cell(
                "boxes",
                agents[agent_id]["boxes"]["bytes"][index],
                agents[agent_id]["boxes"]["boxes"][index],
                None,
            )
            for agent_id in order
        ]
        assert shown == wanted, index
    assert rows.nth(2).get_attribute("aria-current") == "true"
    card.screenshot(path=str(shots / "what-agents-send.png"))

    with page.expect_download() as download:
        card.get_by_role("button", name="Export CSV").click()
    assert download.value.suggested_filename == f"{SCENE_FULL}-payload-sizes.csv"
    text = Path(download.value.path()).read_text(encoding="utf-8")
    lines = list(csv.reader(text.splitlines()))
    assert ",".join(lines[0]) == PAYLOAD_COLUMNS
    assert len(lines) == 1 + len(times) * 3 * len(order)
    for line in lines[1:]:
        scene_id, sample, time_us, agent_id, kind, size, items = line[:7]
        index = int(sample) - 1
        assert scene_id == SCENE_FULL and int(time_us) == times[index]
        value = agents[agent_id][kind]["bytes"][index]
        assert size == ("" if value is None else str(value)), line
        assert (items == "") == (value is None) and (line[9] == "") == (value is not None), line
        assert line[8] == ("run:synthetic" if kind == "boxes" else ""), line
        assert line[10:] == ["", ""], line  # the run has no transmitted sizes

    axe = Path(__file__).resolve().parents[1] / "web" / "node_modules" / "axe-core" / "axe.min.js"
    if axe.exists():
        page.evaluate(axe.read_text(encoding="utf-8"))
        themes: list[str] = []
        toggle = page.locator(
            "button[aria-label='Use light theme'], button[aria-label='Use dark theme']"
        )
        for _ in range(2):
            themes.append(cast(str, page.evaluate("document.documentElement.dataset.theme")))
            found = cast(
                list[dict[str, object]],
                page.evaluate(
                    """async () => {
                        const values = ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'];
                        const card = document.querySelector('.payload-card');
                        const found = await axe.run(card, {runOnly: {type: 'tag', values}});
                        return found.violations.map((item) => ({id: item.id, impact: item.impact}));
                    }"""
                ),
            )
            serious = [item for item in found if item["impact"] in ("serious", "critical")]
            assert serious == [], (themes[-1], serious)
            toggle.first.click()
            session.wait_for(
                lambda: page.evaluate("document.documentElement.dataset.theme") != themes[-1],
                "the other theme",
            )
        assert sorted(themes) == ["dark", "light"], themes


def test_what_agents_send_follows_a_scene_switch_while_the_route_answers(
    browser: Browser, viewer_url: str
) -> None:
    """The measurement of the scene being left is still being answered when another scene
    is chosen. The section shows the new scene's numbers only: its own samples and agents,
    and boxes from its annotations, since it has no run. Choosing the first scene again
    measures it again, with its run."""
    page = browser.new_page(viewport={"width": 1400, "height": 900})
    session = _Session(page, viewer_url)
    try:
        session.open()
        held: list[Route] = []

        def hold(route: Route) -> None:
            held.append(route)

        page.route(f"**/api/scenes/{SCENE_FULL}/payload-sizes*", hold)
        session.wait_for(lambda: page.locator("#prediction-run").count() == 1, "the run list")
        card = page.locator(".payload-card")
        card.scroll_into_view_if_needed()
        card.get_by_role("button", name="Show").click()
        session.wait_for(lambda: len(held) == 1, "the measurement to be asked for")
        assert card.locator(".payload-state").inner_text() == "Measuring what each agent sends…"

        session.choose_scene(SCENE_BARE)
        chart = card.locator("[role=slider]")
        session.wait_for(lambda: chart.count() == 1, "the other scene's chart")
        try:
            held[0].continue_()  # the answer for the scene left behind, if it is still wanted
        except PlaywrightError:
            pass  # the page let that request go when the scene changed
        page.wait_for_timeout(500)
        text = chart.get_attribute("aria-valuetext") or ""
        assert text.startswith(f"Raw points at 0.0 s, sample 1 of {BARE_SAMPLES}. "), text
        assert "vehicle: not measured: no lidar sweep of this agent is stored in the scene." in text
        assert "Vehicle 1" not in text and "RSU 1" not in text, text
        assert card.locator(".payload-body").get_attribute("data-samples") == str(BARE_SAMPLES)
        asked = [url for url in session.requests if "/payload-sizes" in url]
        assert asked[-1] == f"/api/scenes/{SCENE_BARE}/payload-sizes", asked

        card.get_by_role("button", name="Boxes").click()
        assert card.locator(".payload-from").inner_text() == (
            "Boxes from the scene's annotations: no prediction run is shown."
        )
        boxes = chart.get_attribute("aria-valuetext") or ""
        assert f"vehicle: {PAYLOAD_RECORD} bytes, 1 box." in boxes, boxes

        page.unroute(f"**/api/scenes/{SCENE_FULL}/payload-sizes*")
        session.choose_scene(SCENE_FULL)
        from_run = "Boxes from run synthetic: each agent's own detections (source single)."
        session.wait_for(
            lambda: (
                card.locator(".payload-from").count() == 1
                and card.locator(".payload-from").inner_text() == from_run
            ),
            "the first scene measured again with its run",
        )
        assert chart.get_attribute("aria-label") == "Boxes sent per sample"  # the choice stays
        assert session.errors == [], session.errors
    finally:
        page.close()


# ---- Failures ----------------------------------------------------------------------------


def test_a_failure_row_opens_its_frame_at_its_time_in_one_history_entry(session: _Session) -> None:
    """The side panel's "Failures" on the evaluated run of the cooperative scene. Closed it
    asks for nothing. Open, it asks the route for the four stored-score causes and the 20
    worst frames, and shows one table per cause. Choosing a row whose time is not the
    sample shown lands the viewer on that sample with the run and the row's output chosen,
    in one history entry: Back returns to the sample before."""
    page = session.page
    card = page.locator(".failures-card")
    card.scroll_into_view_if_needed()
    run = page.locator("#prediction-run")
    session.wait_for(lambda: run.count() == 1, "the run list")
    assert not [url for url in session.requests if "/failures" in url], "closed: no request"
    card.get_by_role("button", name="Show").click()
    rows = card.locator(".failures-rows button")
    session.wait_for(lambda: rows.count() > 0, "the failure rows")
    asked = [url for url in session.requests if "/failures" in url]
    assert asked == [
        "/api/predictions/synthetic/failures?top=20&group_by=distance%2Cocclusion%2Cagents%2Cclass"
    ], asked
    assert card.locator(".failures-groups").count() == 4

    before = session.slider("aria-valuenow")
    status = session.status()
    places = [
        (
            str(rows.nth(i).get_attribute("data-scene")),
            int(str(rows.nth(i).get_attribute("data-time-us"))),
            str(rows.nth(i).get_attribute("data-output")),
        )
        for i in range(rows.count())
    ]
    choice = next(i for i, place in enumerate(places) if f"at {place[1]} µs" not in status)
    scene, time_us, output = places[choice]
    assert scene == SCENE_FULL
    entries = page.evaluate("window.history.length")
    rows.nth(choice).click()
    session.wait_status(f"{SCENE_FULL} at {time_us} µs")
    assert "No sample" not in session.status()
    agent_id, source = output.split("|")
    chosen = page.locator("#prediction-output")
    session.wait_for(
        lambda: chosen.inner_text().strip() == f"{agent_id} · {source}", "the row's output"
    )
    landed = _hash(page)
    assert f"time_us={time_us}" in landed and "predictions=synthetic" in landed, landed
    assert f"output={agent_id}%7C{source}" in landed, landed
    assert page.evaluate("window.history.length") == entries + 1
    page.go_back()
    session.wait_for(lambda: session.slider("aria-valuenow") == before, "Back to the sample before")


def test_show_list_asks_again_after_a_failed_request(session: _Session) -> None:
    """Show list with the request unchanged asks the route again: after a failed answer
    the same request can be sent once more, and its answer replaces the note."""
    page = session.page
    card = page.locator(".failures-card")
    card.scroll_into_view_if_needed()
    session.wait_for(lambda: page.locator("#prediction-run").count() == 1, "the run list")
    answered: list[str] = []

    def answer(route: Route) -> None:
        answered.append(route.request.url)
        if len(answered) == 1:
            route.fulfill(
                status=503,
                content_type="application/json",
                body=json.dumps({"detail": "the test turned this request away"}),
            )
        else:
            route.continue_()

    page.route(lambda url: "/failures" in url, answer)
    card.get_by_role("button", name="Show", exact=True).click()
    alert = card.get_by_role("alert")
    session.wait_for(
        lambda: alert.count() == 1 and "the test turned this request away" in alert.inner_text(),
        "the note of the failed request",
    )
    assert "Choose Show list to ask again" in alert.inner_text()
    card.get_by_role("button", name="Show list", exact=True).click()
    rows = card.locator(".failures-rows button")
    session.wait_for(lambda: rows.count() > 0, "the rows of the second request")
    assert alert.count() == 0
    asked = [url for url in session.requests if "/failures" in url]
    assert len(asked) == 2 and asked[0] == asked[1], asked


SCENE_FULL_OTHER = "Town03-001"  # the full scene again under another id, without images
FEWER_RUN = "fewer-boxes"  # both full scenes; the vehicle's single output finds nothing
REFERENCE_RUN = "reference"  # both full scenes; every box of the synthetic run


@pytest.fixture(scope="module")
def failures_viewer_url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """The usual roots plus a second full scene and two runs evaluated on both full scenes,
    one worse than the other in every frame of the vehicle's single output, so a list of
    the frames where it is worse has rows in both scenes. Its own server, so the module's
    scenes and runs stay as the other tests expect them."""
    bundle = _bundle_dir()
    if bundle is None:
        _unavailable("no web bundle: set COPERCEIVE_WEB_DIST to a vite build directory")
    scenes, maps, predictions = _write_roots(tmp_path_factory.mktemp("failures"))
    other = replace(_full_scene(), scene_id=SCENE_FULL_OTHER, images=())
    write_scene(other, scenes / SCENE_FULL_OTHER)
    (scenes / SCENE_FULL_OTHER / "COMPLETE.json").write_text("{}\n", encoding="utf-8")
    meta, _ = synthetic_predictions(other)
    boxes = [box for scene in (_full_scene(), other) for box in synthetic_predictions(scene)[1]]
    fewer = [
        box
        for box in boxes
        if not (box.agent_id == "vehicle" and box.source == "single" and box.track_id is not None)
    ]
    for run_id, rows in ((REFERENCE_RUN, boxes), (FEWER_RUN, fewer)):
        write_run(predictions, run_id, replace(meta, run_id=run_id), tuple(rows))
        report = evaluate_run(
            scenes, predictions, run_id, DEFAULT_CONFIG, created_utc="2026-10-17T00:00:00Z"
        )
        assert set(report.evaluated) == {SCENE_FULL, SCENE_FULL_OTHER}, report
    app = create_app(root=scenes, token=None, maps=maps, predictions=predictions, static=bundle)
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, name="viewer-failures-e2e", daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started, "uvicorn did not start"
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)


def test_a_failure_row_in_another_scene_keeps_the_list_it_was_chosen_from(
    browser: Browser, failures_viewer_url: str
) -> None:
    """A list of the frames where one run is worse than another covers every scene both
    evaluated. Choosing a row in another scene opens that scene at the row's time with both
    runs chosen, and the section keeps its request and its rows meanwhile: the list, the
    run compared with and the row count stay, and nothing is asked of the route again."""
    page = browser.new_page(viewport={"width": 1400, "height": 900})
    session = _Session(page, failures_viewer_url)
    try:
        page.goto(
            f"{failures_viewer_url}/#/viewer?scene={SCENE_FULL}&predictions={FEWER_RUN}",
            wait_until="networkidle",
        )
        session.wait_status(SCENE_FULL)
        run = page.locator("#prediction-run")
        session.wait_for(
            lambda: run.count() == 1 and run.inner_text().strip() == FEWER_RUN, "the run"
        )
        card = page.locator(".failures-card")
        card.scroll_into_view_if_needed()
        card.get_by_role("button", name="Show", exact=True).click()
        rows = card.locator(".failures-rows button")
        session.wait_for(lambda: rows.count() > 0, "the worst frames")

        card.get_by_label("List", exact=True).select_option("run-delta")
        card.get_by_label("Compared with run", exact=True).select_option(REFERENCE_RUN)
        card.get_by_label("Rows", exact=True).fill("30")
        card.get_by_role("button", name="Show list", exact=True).click()
        head = card.locator(".failures-list-head").first
        session.wait_for(
            lambda: head.count() == 1 and "worse than run" in head.inner_text(),
            "the two-run list",
        )
        asked = [url for url in session.requests if "/failures" in url]
        assert len(asked) == 2 and f"against={REFERENCE_RUN}" in asked[1], asked
        assert "top=30" in asked[1], asked
        texts = [rows.nth(i).inner_text() for i in range(rows.count())]
        scenes = [str(rows.nth(i).get_attribute("data-scene")) for i in range(rows.count())]
        assert set(scenes) == {SCENE_FULL, SCENE_FULL_OTHER}, scenes

        choice = scenes.index(SCENE_FULL_OTHER)
        time_us = int(str(rows.nth(choice).get_attribute("data-time-us")))
        rows.nth(choice).click()
        session.wait_status(f"{SCENE_FULL_OTHER} at {time_us} µs")
        session.wait_for(
            lambda: f"/api/scenes/{SCENE_FULL_OTHER}/predictions" in session.requests,
            "the run list of the other scene",
        )
        session.wait_for(lambda: run.inner_text().strip() == FEWER_RUN, "the run, kept")
        compare = page.locator("#prediction-compare")
        session.wait_for(
            lambda: compare.inner_text().strip() == f"B: {REFERENCE_RUN}", "the compared run"
        )
        landed = _hash(page)
        assert f"compare={REFERENCE_RUN}" in landed, landed
        page.wait_for_timeout(500)
        assert card.get_by_label("List", exact=True).input_value() == "run-delta"
        assert card.get_by_label("Compared with run", exact=True).input_value() == REFERENCE_RUN
        assert card.get_by_label("Rows", exact=True).input_value() == "30"
        assert [rows.nth(i).inner_text() for i in range(rows.count())] == texts
        assert [url for url in session.requests if "/failures" in url] == asked
        assert session.errors == [], session.errors
    finally:
        page.close()


def test_the_failure_list_and_groups_are_saved_as_shown(
    browser: Browser, failures_viewer_url: str
) -> None:
    """Export list (CSV) and Export groups (CSV) save the rows and the buckets on screen, in
    their order, with the request they answer (not the form, edited since) and the numbers as
    the route gives them. Neither is offered while the answer is on its way or after a refused
    request, and a list without rows offers the groups only. Saving asks the route nothing, and
    the list saves the same after one of its rows has opened another scene."""
    page = browser.new_page(viewport={"width": 1400, "height": 900})
    session = _Session(page, failures_viewer_url)
    held: list[Route] = []

    def answer(route: Route) -> None:
        if held:
            route.continue_()
        else:
            held.append(route)

    def lines(download: Any) -> list[dict[str, str]]:
        text = Path(download.value.path()).read_bytes().decode("utf-8")
        assert text.endswith("\r\n") and "\n" not in text.replace("\r\n", ""), text[:200]
        return list(csv.DictReader(io.StringIO(text, newline="")))

    try:
        page.route(lambda url: "/failures" in url, answer)
        page.goto(
            f"{failures_viewer_url}/#/viewer?scene={SCENE_FULL}&predictions={FEWER_RUN}",
            wait_until="networkidle",
        )
        run = page.locator("#prediction-run")
        session.wait_for(
            lambda: run.count() == 1 and run.inner_text().strip() == FEWER_RUN, "the run"
        )
        card = page.locator(".failures-card")
        card.scroll_into_view_if_needed()
        exports = card.get_by_role("button", name=re.compile("^Export "))
        card.get_by_role("button", name="Show", exact=True).click()
        reading = card.get_by_text(f"Reading the failures of run {FEWER_RUN}")
        session.wait_for(lambda: len(held) == 1 and reading.count() == 1, "the held request")
        assert exports.count() == 0, "offered while the answer is on its way"
        held[0].fulfill(
            status=400,
            content_type="application/json",
            body=json.dumps({"detail": "the test refused this request"}),
        )
        session.wait_for(lambda: card.get_by_role("alert").count() == 1, "the refusal")
        assert exports.count() == 0, "offered after a refused request"

        rows = card.locator(".failures-rows button")
        head = card.locator(".failures-list-head").first
        card.get_by_label("List", exact=True).select_option("run-delta")
        card.get_by_label("Compared with run", exact=True).select_option(REFERENCE_RUN)
        card.get_by_label("Rows", exact=True).fill("3")
        # With this weight the run is worse at two times of each scene, by 6 and by 4: 4 rows,
        # of which 3 are asked for and the first two tie. With the defaults one time is unchanged.
        weights = '{"class_weights": {"car": 3}}'
        card.get_by_text("Bins and weights", exact=True).click()
        card.get_by_label("Weights (JSON").fill(weights)
        card.get_by_role("button", name="Show list", exact=True).click()
        session.wait_for(
            lambda: head.count() == 1 and "worse than run" in head.inner_text(),
            "the two-run list",
        )
        assert exports.all_inner_texts() == ["Export list (CSV)", "Export groups (CSV)"]
        asked = [url for url in session.requests if "/failures" in url]
        document: Any = page.request.get(f"{failures_viewer_url}{asked[-1]}").json()["failures"]
        card.get_by_label("Rows", exact=True).fill("7")  # not asked for: the file must say 3

        with page.expect_download() as download:
            exports.first.click()
        name = f"failures-{FEWER_RUN}-run-delta-vs-{REFERENCE_RUN}.csv"
        assert download.value.suggested_filename == name
        saved = card.locator(".failures-saved")
        note = f"Your browser saves the failure list as {name}."
        session.wait_for(lambda: saved.inner_text() == note, "the note of the saved list")
        listed = lines(download)
        assert len(listed) == rows.count() == 3
        assert document["list"]["total"] == 4
        assert [line["value"] for line in listed] == ["6", "6", "4"]
        for index, line in enumerate(listed):
            shown, row = rows.nth(index), document["list"]["rows"][index]
            assert shown.inner_text().startswith(f"{line['rank']}. "), line
            assert line["scene_id"] == shown.get_attribute("data-scene"), line
            assert line["time_us"] == shown.get_attribute("data-time-us"), line
            output = f"{line['agent_id']}|{line['source']}"
            assert output == shown.get_attribute("data-output"), line
            for key in ("value", "badness", "reference"):
                assert float(line[key]) == row[key], (key, line)
            assert line["object_ids"] == ";".join(row["object_ids"]), line
            keys = ("run_id", "list", "against", "weights", "top", "total")
            asked_for = [FEWER_RUN, "run-delta", REFERENCE_RUN, weights, "3", "4"]
            assert [line[key] for key in keys] == asked_for, line

        with page.expect_download() as download:
            exports.last.press("Enter")
        assert download.value.suggested_filename == f"failures-{FEWER_RUN}-groups.csv"
        buckets = [
            (cause, bucket)
            for cause, block in document["groups"]["causes"].items()
            for bucket in block["buckets"]
        ]
        table = card.locator(".failures-groups tbody tr")
        grouped = lines(download)
        assert len(grouped) == table.count() == len(buckets) > 0
        for index, line in enumerate(grouped):
            cause, bucket = buckets[index]
            cells = table.nth(index).locator("th, td").all_text_contents()
            shown_counts = [cells[0], cells[1], cells[2], cells[4]]
            keys = ("bucket", "misses", "false_positives", "frames")
            assert [line[key] for key in keys] == shown_counts, line
            assert line["cause"] == cause and float(line["badness"]) == bucket["badness"], line
            assert line["weights"] == weights, line
        assert [url for url in session.requests if "/failures" in url] == asked

        # The second row opens the other scene. The list stays on screen and is saved the same.
        assert (listed[1]["scene_id"], listed[1]["time_us"]) == (SCENE_FULL_OTHER, "200000")
        rows.nth(1).click()
        session.wait_status(f"{SCENE_FULL_OTHER} at 200000 µs")
        session.wait_for(
            lambda: f"/api/scenes/{SCENE_FULL_OTHER}/predictions" in session.requests,
            "the run list of the other scene",
        )
        session.wait_for(lambda: run.inner_text().strip() == FEWER_RUN, "the run, kept")
        with page.expect_download() as download:
            exports.first.click()
        assert lines(download) == listed
        assert [url for url in session.requests if "/failures" in url] == asked

        # No frame carries this tag without a latency run, so the list is empty.
        card.get_by_label("List", exact=True).select_option("tag")
        card.get_by_label("Tag", exact=True).select_option("latency_sensitive")
        card.get_by_role("button", name="Show list", exact=True).click()
        session.wait_for(
            lambda: head.count() == 1 and "latency_sensitive" in head.inner_text(),
            "the empty list",
        )
        assert rows.count() == 0
        assert exports.all_inner_texts() == ["Export groups (CSV)"]
        assert session.errors == [], session.errors
    finally:
        page.close()


def test_the_desktop_app_saves_one_failure_file_at_a_time(session: _Session) -> None:
    """The app keeps one chosen destination, so while the save dialog is open both export
    buttons are off, also after a new list and after hiding and showing the section. The save
    that then fails still says so under the list shown by then, and the next Show list clears
    that sentence."""
    page = session.page
    page.add_init_script(
        """
        window.__COPERCEIVE_DESKTOP__ = true;
        window.__TEST_DIALOGS__ = [];
        window.__TAURI_INTERNALS__ = {
            transformCallback: () => 0,
            invoke: async (cmd, args) => {
                if (cmd === 'pick_save_path') {
                    return new Promise((choose) => {
                        window.__TEST_DIALOGS__.push({ name: args.defaultName, choose });
                    });
                }
                if (cmd === 'save_exported_file') throw 'the folder is read-only';
                return null;
            }
        };
        """
    )
    page.reload(wait_until="networkidle")
    session.wait_status(SCENE_FULL)
    session.wait_for(lambda: page.locator("#prediction-run").count() == 1, "the run list")
    card = page.locator(".failures-card")
    card.scroll_into_view_if_needed()
    rows = card.locator(".failures-rows button")
    exports = card.get_by_role("button", name=re.compile("^Export "))
    saved = card.locator(".failures-saved")

    def dialogs() -> list[str]:
        names: list[str] = page.evaluate("window.__TEST_DIALOGS__.map((dialog) => dialog.name)")
        return names

    def answered(count: int) -> None:
        """The rows of the ``count``-th request of this page are shown."""
        session.wait_for(
            lambda: (
                len([url for url in session.requests if "/failures" in url]) == count
                and rows.count() > 0
            ),
            f"the answer to request {count}",
        )

    def off() -> list[bool]:
        return [exports.nth(index).is_disabled() for index in range(exports.count())]

    card.get_by_role("button", name="Show", exact=True).click()
    answered(1)
    assert off() == [False, False]
    exports.first.click()
    session.wait_for(lambda: len(dialogs()) == 1, "the save dialog")
    assert dialogs() == ["failures-synthetic-ranking.csv"]
    assert off() == [True, True], "a second save is offered while the dialog is open"

    card.get_by_role("button", name="Show list", exact=True).click()
    answered(2)
    assert off() == [True, True], "a second save is offered after a new list"
    card.get_by_role("button", name="Hide", exact=True).click()
    card.get_by_role("button", name="Show", exact=True).click()
    answered(3)
    assert off() == [True, True], "a second save is offered after hiding the section"
    assert saved.inner_text() == ""

    page.evaluate("() => { window.__TEST_DIALOGS__[0].choose('/exports/list.csv'); }")
    refused = (
        "The failure list was not saved: the folder is read-only. Export it again and choose "
        "another folder, or ask for fewer rows if it is too large."
    )
    session.wait_for(lambda: saved.inner_text() == refused, "the sentence of the refused save")
    assert off() == [False, False]
    card.get_by_role("button", name="Show list", exact=True).click()
    answered(4)
    assert saved.inner_text() == ""

    exports.last.click()
    session.wait_for(lambda: len(dialogs()) == 2, "the second save dialog")
    assert dialogs()[1] == "failures-synthetic-groups.csv"
    assert session.errors == [], session.errors


# ---- Agent disagreement ------------------------------------------------------------------

SCENE_DISAGREE = "disagree-000"  # tests/disagreement_fixture.py: one record kind per sample
SCENE_DISAGREE_OTHER = "disagree-001"  # two presence records at 0 us, nothing else


def _disagree_scenes() -> tuple[Scene, Scene]:
    first = disagreement_scene(SCENE_DISAGREE)
    first = replace(first, agents=display_names(first.agents))
    lone = replace(first.annotations[1], track_id="6", center=(-30.0, 0.0, 0.8))
    annotations = (*first.annotations[:3], lone)
    second = replace(
        first,
        scene_id=SCENE_DISAGREE_OTHER,
        annotations=annotations,
        objects=shared_objects(annotations),
    )
    return first, second


@pytest.fixture(scope="module")
def disagree_viewer_url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    bundle = _bundle_dir()
    if bundle is None:
        _unavailable("no web bundle: set COPERCEIVE_WEB_DIST to a vite build directory")
    scenes = tmp_path_factory.mktemp("disagree") / "scenes"
    for scene in _disagree_scenes():
        write_scene(scene, scenes / scene.scene_id)
        (scenes / scene.scene_id / "COMPLETE.json").write_text("{}\n", encoding="utf-8")
    app = create_app(root=scenes, token=None, static=bundle)
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, name="viewer-disagree-e2e", daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started, "uvicorn did not start"
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)


@pytest.fixture
def disagreeing(browser: Browser, disagree_viewer_url: str) -> Iterator[_Session]:
    page = browser.new_page(viewport={"width": 1400, "height": 900})
    try:
        session = _Session(page, disagree_viewer_url)
        page.goto(f"{session.base}/#/viewer", wait_until="networkidle")
        session.wait_status(f"{SCENE_DISAGREE} at 0 µs")
        yield session
        assert session.errors == [], session.errors
    finally:
        page.close()


def _disagree_rows(session: _Session) -> list[str]:
    rows = session.page.locator("ol.disagree-list > li")
    return [rows.nth(i).get_attribute("data-kind") or "" for i in range(rows.count())]


def _disagree_marks(session: _Session) -> list[list[object]]:
    """[kind, part, material type, dash size] of each drawn mark, while the group is shown."""
    return cast(
        list[list[object]],
        session.page.evaluate(
            """() => {
                const group = window.__COPERCEIVE_STAGE__.disagreement;
                if (!group.visible) return [];
                return group.children.map((line) => [
                    line.userData.kind, line.userData.part, line.material.type,
                    line.material.dashSize ?? null, group.userData.key,
                ]);
            }"""
        ),
    )


def _turn_disagreement_on(session: _Session) -> None:
    toggle = session.page.get_by_role("switch", name="Show disagreement")
    assert toggle.get_attribute("aria-checked") == "false"
    assert not any("/disagreement" in url for url in session.requests), session.requests
    toggle.focus()
    session.page.keyboard.press("Enter")
    assert toggle.get_attribute("aria-checked") == "true"


def test_disagreement_is_off_until_asked_and_marks_each_kind_with_its_own_line(
    disagreeing: _Session,
) -> None:
    """Off by default and nothing is asked of the server. On (from the keyboard), the
    sample's records are listed and their boxes marked: a presence record with a dotted
    outline and a dotted ring, a pose difference with a solid outline and a joining line, a
    class difference with long dashes. Off again, the marks go."""
    page = disagreeing.page
    _turn_disagreement_on(disagreeing)
    disagreeing.wait_for(lambda: _disagree_rows(disagreeing) == ["presence"], "the 0 µs records")
    key = f"{SCENE_DISAGREE}|0"
    disagreeing.wait_for(lambda: len(_disagree_marks(disagreeing)) == 2, "the presence marks")
    assert _disagree_marks(disagreeing) == [
        ["presence", "outline", "LineDashedMaterial", 0.1, key],
        ["presence", "place", "LineDashedMaterial", 0.1, key],
    ]
    page.get_by_role("button", name="Next scored sample").focus()
    page.keyboard.press("Enter")
    disagreeing.wait_status(f"{SCENE_DISAGREE} at 100000 µs")
    disagreeing.wait_for(
        lambda: _disagree_rows(disagreeing) == ["geometry", "class"], "the 100 000 µs records"
    )
    key = f"{SCENE_DISAGREE}|100000"
    disagreeing.wait_for(lambda: len(_disagree_marks(disagreeing)) == 3, "the pair marks")
    assert _disagree_marks(disagreeing) == [
        ["geometry", "outline", "LineBasicMaterial", None, key],
        ["class", "outline", "LineDashedMaterial", 0.6, key],
        ["geometry", "link", "LineBasicMaterial", None, key],
    ]
    legend = page.locator("ul[aria-label='Disagreement legend']").inner_text()
    assert "solid outline on both boxes" in legend and "long dashes" in legend
    assert "1 record in this scene pairs two boxes by a shared track id" in legend
    page.get_by_role("switch", name="Show disagreement").click()
    disagreeing.wait_for(lambda: _disagree_marks(disagreeing) == [], "the marks to go")
    assert page.locator("ol.disagree-list").count() == 0
    assert page.locator(".marker-disagree").count() == 0


def test_disagreement_jumps_go_to_the_sample_and_scored_samples_are_on_the_timeline(
    disagreeing: _Session,
) -> None:
    """The three scored samples are marked on the timeline. A row's jump and the
    previous/next buttons go through the address like any link to a place: the playhead
    moves, the address names the time, and Back returns to the sample before."""
    page = disagreeing.page
    _turn_disagreement_on(disagreeing)
    disagreeing.wait_for(lambda: page.locator(".marker-disagree").count() == 3, "timeline marks")
    titles = [page.locator(".marker-disagree").nth(i).get_attribute("title") for i in range(3)]
    assert titles == [f"Agents disagree at sample {n}" for n in (2, 3, 4)]
    assert page.get_by_role("button", name="Previous scored sample").is_disabled()
    jump = page.locator("ol.disagree-list > li[data-kind=presence] button")
    assert jump.count() == 1  # Vehicle 2 labels no time before 0 µs
    label = jump.get_attribute("aria-label") or ""
    # The visible text starts the accessible name, so saying it reaches the button.
    assert label.startswith(f"{jump.inner_text()}: ") and label.endswith("label time after")
    assert jump.inner_text() == "Go to 100000 µs"
    disagreeing.wait_for(lambda: "time_us=0" in _hash(page), "the address to name 0 µs")
    jump.click()
    disagreeing.wait_status(f"{SCENE_DISAGREE} at 100000 µs")
    disagreeing.wait_for(lambda: "time_us=100000" in _hash(page), "the address to name the time")
    assert f"scene={SCENE_DISAGREE}" in _hash(page)
    page.go_back()
    disagreeing.wait_status(f"{SCENE_DISAGREE} at 0 µs")
    page.get_by_role("button", name="Next scored sample").click()
    disagreeing.wait_status(f"{SCENE_DISAGREE} at 100000 µs")
    page.get_by_role("button", name="Next scored sample").click()
    disagreeing.wait_status(f"{SCENE_DISAGREE} at 200000 µs")
    disagreeing.wait_for(lambda: _disagree_rows(disagreeing) == ["geometry"], "the far pair")
    far = page.locator("ol.disagree-list > li").first
    assert far.get_attribute("data-far") == "true"
    assert "they may be two objects" in far.inner_text()
    disagreeing.wait_for(
        lambda: [row[1] for row in _disagree_marks(disagreeing)] == ["outline", "far-link"],
        "the far pair's marks",
    )
    page.get_by_role("button", name="Next scored sample").click()
    disagreeing.wait_status(f"{SCENE_DISAGREE} at 250000 µs")
    disagreeing.wait_for(lambda: _disagree_rows(disagreeing) == ["timing"], "the timing record")
    assert page.get_by_role("button", name="Next scored sample").is_disabled()
    assert _disagree_marks(disagreeing) == []  # a timing record has no box to mark
    page.locator("ol.disagree-list > li[data-kind=timing] button").click()
    disagreeing.wait_status(f"{SCENE_DISAGREE} at 200000 µs")


def test_a_scene_switch_while_the_disagreement_answer_is_on_its_way_shows_the_new_scene(
    disagreeing: _Session,
) -> None:
    """The answer for the scene being left arrives after another scene has opened: the list,
    the marks and the timeline show the new scene's records only."""
    page = disagreeing.page
    _turn_disagreement_on(disagreeing)
    disagreeing.wait_for(lambda: _disagree_rows(disagreeing) == ["presence"], "the first answer")
    held: list[Route] = []

    def hold(route: Route) -> None:
        held.append(route)

    page.route(lambda url: f"/api/scenes/{SCENE_DISAGREE}/disagreement" in url, hold)
    _set_hash(page, f"scene={SCENE_DISAGREE}&time_us=100000")
    disagreeing.wait_status(f"{SCENE_DISAGREE} at 100000 µs")
    disagreeing.wait_for(lambda: len(held) == 1, "the 100 000 µs answer to be held")
    assert _disagree_rows(disagreeing) == []  # the 0 µs records are never shown at 100 000 µs
    _set_hash(page, f"scene={SCENE_DISAGREE_OTHER}")
    disagreeing.wait_status(f"{SCENE_DISAGREE_OTHER} at 0 µs")
    disagreeing.wait_for(
        lambda: _disagree_rows(disagreeing) == ["presence", "presence"], "the new scene's records"
    )
    try:
        held[0].continue_()
    except PlaywrightError:
        pass  # the viewer cancelled the request when the scene changed
    page.wait_for_timeout(500)
    assert _disagree_rows(disagreeing) == ["presence", "presence"]
    marks = _disagree_marks(disagreeing)
    assert [row[1] for row in marks] == ["outline", "place"]
    assert {row[4] for row in marks} == {f"{SCENE_DISAGREE_OTHER}|0"}
    assert page.locator(".marker-disagree").count() == 0  # no scored sample in that scene


# ---- Transmitted features, and accuracy against bytes --------------------------------------

BUDGET_RUNS = ["alone", "early", "late", "mid-2", "mid-32", "mid-8", "other-8"]


@dataclass(frozen=True)
class _BudgetViewer:
    url: str
    files: dict[str, bytes]  # what `coperceive eval budget --out` wrote for BUDGET_RUNS


@pytest.fixture(scope="module")
def budget_viewer(tmp_path_factory: pytest.TempPathFactory) -> Iterator[_BudgetViewer]:
    """tests/budget_fixture.py: seven scored runs of two small scenes, the command's files for
    them, and the three runs of ``write_odd_set``."""
    bundle = _bundle_dir()
    if bundle is None:
        _unavailable("no web bundle: set COPERCEIVE_WEB_DIST to a vite build directory")
    base = tmp_path_factory.mktemp("budget")
    root, out = base / "scenes", base / "report"
    write_budget_set(root)
    write_odd_budget_set(root)
    said = ["--payload", "late=boxes", "--payload", "early=raw_points"]
    main(["eval", "budget", *BUDGET_RUNS, "--root", str(root), *said, "--out", str(out)])
    files = {path.name: path.read_bytes() for path in out.iterdir()}
    app = create_app(root=root, token=None, static=bundle)
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, name="viewer-budget-e2e", daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started, "uvicorn did not start"
    yield _BudgetViewer(f"http://127.0.0.1:{port}", files)
    server.should_exit = True
    thread.join(timeout=10)


@pytest.fixture
def budgeting(browser: Browser, budget_viewer: _BudgetViewer) -> Iterator[_Session]:
    page = browser.new_page(viewport={"width": 1400, "height": 900})
    try:
        session = _Session(page, budget_viewer.url)
        page.goto(f"{session.base}/#/viewer", wait_until="networkidle")
        session.wait_status("one at 0 µs")
        yield session
        assert session.errors == [], session.errors
    finally:
        page.close()


def test_what_agents_send_shows_the_features_a_run_transmitted(budgeting: _Session) -> None:
    """The third payload: the sizes in the run's transmitted.json, with the bit width. The
    receiver is said to receive, not to be unmeasured; a run without sizes says why."""
    page = budgeting.page
    run = page.locator("#prediction-run")
    budgeting.wait_for(lambda: run.count() == 1, "the run menu")
    run.click()
    page.get_by_role("option", name="mid-8", exact=True).click()
    card = page.locator(".payload-card")
    card.scroll_into_view_if_needed()
    card.get_by_role("button", name="Show").click()
    card.get_by_role("button", name="Features").click()
    source = card.locator(".payload-from")
    wanted = "Features of run mid-8, sent as codes of 8 bits a value, from fused."
    budgeting.wait_for(lambda: source.inner_text().startswith(wanted), "the features of the run")
    chart = card.locator("[role=slider]")
    assert chart.get_attribute("aria-label") == "Features sent per sample"
    text = chart.get_attribute("aria-valuetext") or ""
    assert text.count(": 100 bytes.") == 2 and ": receives, so it sends nothing." in text, text
    assert "not measured" not in text, text
    assert text.endswith("Total of 2 measured agents: 200 bytes."), text
    legend = card.locator(".payload-legend .payload-missing")
    assert [legend.nth(i).text_content() for i in range(legend.count())] == ["receives"]
    card.get_by_role("button", name="Show table").click()
    totals = card.locator(".payload-table tbody tr td:last-child")
    budgeting.wait_for(lambda: totals.count() == 2, "the table")
    # Of the two agents that could send, rsu has no pose at the second sample.
    assert [totals.nth(i).text_content() for i in range(totals.count())] == [
        "200",
        "100 (1 of 2 agents)",
    ]
    first = card.locator(".payload-table tbody tr").first.locator("td")
    assert sorted(first.nth(i).text_content() or "" for i in range(1, first.count() - 1)) == [
        "100",
        "100",
        "receives",
    ]
    with page.expect_download() as download:
        card.get_by_role("button", name="Export CSV").click()
    lines = list(csv.reader(Path(download.value.path()).read_text(encoding="utf-8").splitlines()))
    features = [line for line in lines if line[4] == "features"]
    assert [line[5] for line in features if line[3] == "car-b"] == ["100", "100"]
    assert all(line[10:] == ["run:mid-8", "8"] for line in features)

    run.click()
    page.get_by_role("option", name="late", exact=True).click()
    said = card.locator(".payload-readout")
    budgeting.wait_for(
        lambda: said.count() == 1 and "run late has no transmitted sizes" in said.inner_text(),
        "the reason a run without sizes has none",
    )


def test_accuracy_against_bytes_shows_and_saves_what_the_command_writes(
    budgeting: _Session, budget_viewer: _BudgetViewer, shots: Path
) -> None:
    """Closed it asks for nothing. A refusal is the module's sentence; the report is the
    command's table, plot and notes; the saved zip holds the command's files byte for byte.
    The viewer's keys do nothing behind the window, and Escape gives the focus back."""
    page = budgeting.page
    files = budget_viewer.files
    opener = page.locator(".accuracy-card").get_by_role("button", name="Open")
    budgeting.wait_for(lambda: opener.is_enabled(), "the run list")
    # Playback stops for the window: another scene behind it would take the report away.
    assert page.locator("button[aria-label=Loop][aria-pressed=true]").count() == 1
    page.locator("button[aria-label=Play]").click()
    budgeting.wait_for(lambda: page.locator("button[aria-label=Pause]").count() == 1, "playing")
    opener.focus()
    page.keyboard.press("Enter")
    dialog = page.get_by_role("dialog", name="Accuracy against bytes per frame")
    assert dialog.count() == 1
    budgeting.wait_for(lambda: page.locator("button[aria-label=Play]").count() == 1, "paused")
    compare = dialog.get_by_role("button", name="Compare")
    assert compare.is_disabled()
    boxes = dialog.get_by_role("checkbox")
    assert boxes.count() == len(BUDGET_RUNS) + len(ODD_BUDGET_RUNS)
    for run_id in BUDGET_RUNS:
        dialog.get_by_role("checkbox", name=run_id, exact=True).check()
    assert not [url for url in budgeting.requests if "communication-budget" in url]

    compare.click()
    alert = dialog.get_by_role("alert")
    budgeting.wait_for(lambda: alert.count() == 1, "the refusal")
    assert "run.json of run 'early' does not say what its agents sent" in alert.inner_text()
    assert "--payload is the list beside each run" in alert.inner_text()
    for run_id, kind in (("early", "raw_points"), ("late", "boxes")):
        dialog.get_by_label(f"Sent by the agents of {run_id}", exact=True).select_option(kind)
    assert alert.count() == 0  # a changed choice takes the old answer away

    compare.click()
    rows = dialog.locator("tbody tr")
    budgeting.wait_for(lambda: rows.count() == len(BUDGET_RUNS), "the report")
    document = json.loads(files["communication-budget.json"])
    header, wanted = table_cells(document)
    heads = dialog.locator("thead th")
    assert [heads.nth(i).text_content() for i in range(1, heads.count())] == header[1:]
    for index, cells in enumerate(wanted):
        found = rows.nth(index).locator("th, td")
        assert [found.nth(i).text_content() for i in range(found.count())] == cells
    remarks = dialog.get_by_role("list", name="Warnings and notes").locator("li")
    assert [remarks.nth(i).text_content() for i in range(remarks.count())] == [
        *(item["message"] for item in document["warnings"]),
        *document["notes"],
    ]
    assert dialog.locator(".accuracy-caption").text_content() == document["caption"]
    assert document["lines"] == [["mid-2", "mid-8", "mid-32"]]
    joined = dialog.locator(".accuracy-joined")
    assert joined.count() == 1
    assert joined.text_content() == "Joined by a line: mid-2, mid-8, mid-32."
    plot = dialog.get_by_role("img")
    encoded = (plot.get_attribute("src") or "").removeprefix("data:image/png;base64,")
    assert base64.b64decode(encoded) == files["communication-budget.png"]
    budgeting.wait_for(
        lambda: bool(plot.evaluate("image => image.complete && image.naturalWidth > 0")), "the plot"
    )
    page.screenshot(path=str(shots / "accuracy-against-bytes.png"))

    with page.expect_download() as download:
        dialog.get_by_role("button", name="Save the files").click()
    assert download.value.suggested_filename == "communication-budget.zip"
    with zipfile.ZipFile(download.value.path()) as archive:
        assert {name: archive.read(name) for name in archive.namelist()} == files

    axe = Path(__file__).resolve().parents[1] / "web" / "node_modules" / "axe-core" / "axe.min.js"
    if axe.exists():
        page.evaluate(axe.read_text(encoding="utf-8"))
        theme = "document.documentElement.dataset.theme"
        for name in ("light", "dark"):
            page.evaluate(f"(name) => {{ {theme} = name; }}", name)
            serious = page.evaluate(
                """async () => {
                    const values = ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'];
                    const box = document.querySelector('.accuracy-dialog');
                    const found = await axe.run(box, {runOnly: {type: 'tag', values}});
                    return found.violations
                        .filter((item) => ['serious', 'critical'].includes(item.impact))
                        .map((item) => item.id);
                }"""
            )
            assert serious == [], (name, serious)

    # The viewer steps a sample on an arrow key; not while this window has the focus.
    dialog.get_by_role("button", name="Save the files").focus()
    page.keyboard.press("ArrowRight")
    page.keyboard.press("Escape")
    budgeting.wait_for(lambda: dialog.count() == 0, "the window to close")
    assert budgeting.slider("aria-valuenow") == 0
    assert opener.evaluate("button => button === document.activeElement")


def test_accuracy_against_bytes_shows_its_warning_a_fault_and_a_size_that_is_missing(
    budgeting: _Session,
) -> None:
    """Runs scored under two evaluation presets, one with a fault spec and one without sizes:
    the warning is the first remark, and a missing size is an empty cell with its reason."""
    page = budgeting.page
    opener = page.locator(".accuracy-card").get_by_role("button", name="Open")
    budgeting.wait_for(lambda: opener.is_enabled(), "the run list")
    opener.click()
    dialog = page.get_by_role("dialog", name="Accuracy against bytes per frame")
    for run_id in ODD_BUDGET_RUNS:
        dialog.get_by_role("checkbox", name=run_id, exact=True).check()
    kind = dialog.get_by_label("Sent by the agents of odd-unsized", exact=True)
    kind.select_option("features")
    dialog.get_by_role("button", name="Compare").click()
    rows = dialog.locator("tbody tr")
    budgeting.wait_for(lambda: rows.count() == len(ODD_BUDGET_RUNS), "the report")
    remarks = dialog.get_by_role("list", name="Warnings and notes").locator("li")
    said = remarks.first.text_content() or ""
    assert said.startswith("warning: runs 'odd-fault' and 'odd-mapped' "), said
    assert "evaluation preset" in said and "griffin-25m-acceptance-iou-mapped-v1" in said, said
    cells = [
        [row.nth(i).text_content() or "" for i in range(row.count())]
        for row in (rows.nth(index).locator("th, td") for index in range(rows.count()))
    ]
    assert [row[1] for row in cells] == ["odd-mapped", "odd-fault", "odd-unsized"]
    assert cells[1][-1] == "with a fault spec"
    assert cells[2][-5:-1] == ["", "", "", ""]
    assert cells[2][-1].startswith("not measured: the run has no transmitted sizes")
    assert dialog.locator(".accuracy-joined").count() == 0


# ---- Agent contribution ------------------------------------------------------------------


@dataclass(frozen=True)
class _ContributionViewer:
    url: str
    document: dict[str, Any]
    csv: bytes
    scenes: Path


@pytest.fixture(scope="module")
def contribution_viewer(tmp_path_factory: pytest.TempPathFactory) -> Iterator[_ContributionViewer]:
    """tests/contribution_fixture.py: the clean run, a run without car-b and one without
    rsu, and the document of `eval contribution report` beside the clean run."""
    bundle = _bundle_dir()
    if bundle is None:
        _unavailable("no web bundle: set COPERCEIVE_WEB_DIST to a vite build directory")
    base = tmp_path_factory.mktemp("contribution")
    document = write_contribution_set(base / "scenes", base / "contribution.csv")
    app = create_app(root=base / "scenes", token=None, static=bundle)
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, name="viewer-contribution-e2e", daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started, "uvicorn did not start"
    loaded = cast(dict[str, Any], json.loads(document.read_text(encoding="utf-8")))
    csv_bytes = (base / "contribution.csv").read_bytes()
    yield _ContributionViewer(f"http://127.0.0.1:{port}", loaded, csv_bytes, base / "scenes")
    server.should_exit = True
    thread.join(timeout=10)


@pytest.fixture
def contributing(browser: Browser, contribution_viewer: _ContributionViewer) -> Iterator[_Session]:
    page = browser.new_page(viewport={"width": 1400, "height": 900})
    try:
        session = _Session(page, contribution_viewer.url)
        page.goto(f"{session.base}/#/viewer", wait_until="networkidle")
        session.wait_status(f"{SCENE_CONTRIBUTION} at 0 µs")
        yield session
        assert session.errors == [], session.errors
    finally:
        page.close()


def _contribution_rows(session: _Session) -> list[str]:
    rows = session.page.locator("ol.contribution-list > li")
    return [rows.nth(i).get_attribute("data-change") or "" for i in range(rows.count())]


def _contribution_marks(session: _Session) -> list[list[object]]:
    """[change, part, material type, dash size, key] of each drawn mark, while shown."""
    return cast(
        list[list[object]],
        session.page.evaluate(
            """() => {
                const group = window.__COPERCEIVE_STAGE__.contribution;
                if (!group.visible) return [];
                return group.children.map((line) => [
                    line.userData.change, line.userData.part, line.material.type,
                    line.material.dashSize ?? null, group.userData.key,
                ]);
            }"""
        ),
    )


def _turn_contribution_on(session: _Session) -> None:
    toggle = session.page.get_by_role("switch", name="Show agent contribution")
    assert toggle.get_attribute("aria-checked") == "false"
    assert not any("/contribution" in url for url in session.requests), session.requests
    toggle.focus()
    session.page.keyboard.press("Enter")
    assert toggle.get_attribute("aria-checked") == "true"


def test_agent_contribution_table_equals_the_document_and_a_change_jumps_to_its_box(
    contributing: _Session, contribution_viewer: _ContributionViewer
) -> None:
    """Off until asked. On, the table holds the document's numbers per agent (N_k, V_k,
    the box counts and the mAP differences), the measure is stated with its formula, the
    changes at the sample are listed and marked by pattern, a row's button marks its box and
    centres the view on it, and Export CSV saves the report's table byte for byte."""
    page = contributing.page
    document = contribution_viewer.document
    _turn_contribution_on(contributing)
    table = page.locator("table.contribution-table tbody tr")
    contributing.wait_for(lambda: table.count() == 2, "the per-agent table")
    keys = ["0.5", "0.7"]
    for index, agent in enumerate(document["agents"]):
        row = table.nth(index)
        assert row.get_attribute("data-agent") == agent["agent_id"]
        cells = row.locator("td")
        values = [cells.nth(i).get_attribute("data-value") for i in range(cells.count())]
        wanted = [agent["frames_with_agent"], agent["net_detections"], agent["measure"]]
        wanted += [agent["counts"][kind] for kind in ("kept", "moved", "lost", "gained")]
        wanted += [agent["difference"]["ap"][key] for key in keys]
        assert [None if v == "" else float(v or "nan") for v in values] == wanted
    measure = page.locator(".contribution .panel-note", has_text="net detections added")
    assert document["measure"]["formula"] in measure.inner_text()
    assert "detections per frame" in measure.inner_text()

    key = f"{SCENE_CONTRIBUTION}|0"
    contributing.wait_for(
        lambda: _contribution_rows(contributing) == ["moved", "lost", "gained"], "the changes"
    )
    contributing.wait_for(lambda: len(_contribution_marks(contributing)) == 4, "the marks")
    assert _contribution_marks(contributing) == [
        ["moved", "outline", "LineBasicMaterial", None, key],
        ["lost", "outline", "LineDashedMaterial", 0.9, key],
        ["gained", "outline", "LineDashedMaterial", 0.08, key],
        ["moved", "link", "LineBasicMaterial", None, key],
    ]
    # Each legend row reads as words with a space between the name and its pattern.
    lost_row = page.locator("ul[aria-label='Contribution legend'] > li").nth(2)
    assert "Lost without the agent double outline in long dashes" in (lost_row.text_content() or "")
    page.get_by_role("button", name="Go to box 2: Lost without the agent").click()
    chosen = page.locator("ol.contribution-list > li[aria-current=true]")
    contributing.wait_for(lambda: chosen.get_attribute("data-change") == "lost", "the chosen row")

    def placed() -> object:
        return page.evaluate(
            """() => {
                const stage = window.__COPERCEIVE_STAGE__;
                const at = stage.highlight.position;
                return [stage.highlight.visible, at.x, at.y, stage.controls.target.x];
            }"""
        )

    # The lost box is B of the clean run, at (20, 0): marked, and the orbit centred on it.
    contributing.wait_for(lambda: placed() == [True, 20, 0, 20], "the box to be marked")

    with page.expect_download() as download:
        page.get_by_role("button", name="Export CSV of the agent contribution table").click()
    assert download.value.suggested_filename == f"contribution-{CONTRIBUTION_CLEAN}.csv"
    assert Path(download.value.path()).read_bytes() == contribution_viewer.csv


def test_agent_contribution_follows_the_agent_and_the_sample_and_names_a_run_without_one(
    contributing: _Session,
) -> None:
    """Choosing rsu shows its changes; Next change goes to the sample where the clean run's
    box C is lost although rsu was not left out there, and says so. A run with no document
    beside it gets the sentence that says how to write one."""
    page = contributing.page
    _turn_contribution_on(contributing)
    choose = page.get_by_label("Boxes that change without")
    contributing.wait_for(lambda: choose.count() == 1, "the agent choice")
    choose.select_option("rsu")
    contributing.wait_for(lambda: _contribution_rows(contributing) == ["lost"], "rsu's change")
    assert page.get_by_role("button", name="Previous change").is_disabled()
    for name in ("Previous change", "Next change"):
        assert page.get_by_role("button", name=name).get_attribute("class") == "ghost"
    page.get_by_role("button", name="Next change").click()
    contributing.wait_status(f"{SCENE_CONTRIBUTION} at 100000 µs")
    late = page.locator("ol.contribution-list > li")
    said = "was not left out at this sample"
    contributing.wait_for(lambda: said in late.inner_text(), "the note on the late change")
    assert page.get_by_role("button", name="Next change").is_disabled()

    run = page.locator("#prediction-run")
    run.click()
    page.get_by_role("option", name=CONTRIBUTION_RUNS["rsu"], exact=True).click()
    note = page.locator(".contribution [role=status]")
    contributing.wait_for(lambda: "has no contribution document" in note.inner_text(), "the note")
    assert f"--json PREDICTIONS/{CONTRIBUTION_RUNS['rsu']}/contribution.json" in note.inner_text()
    assert _contribution_marks(contributing) == []


def _box_document(viewer: _ContributionViewer, a: str, b: str) -> dict[str, Any]:
    """The route's body for runs ``a`` and ``b``, built here from the same files."""
    built = build_box_comparison(viewer.scenes / "predictions", SCENE_CONTRIBUTION, a, b)
    return cast(dict[str, Any], json.loads(render_box_comparison(built)))


def _cells(row: Locator) -> list[object]:
    """The data-value of each cell of a table row: a number, None when undefined, or text."""
    cells = row.locator("td")
    out: list[object] = []
    for i in range(cells.count()):
        value = cells.nth(i).get_attribute("data-value") or ""
        out.append(None if value == "" else value if value == "no objects" else float(value))
    return out


def _drawn(session: _Session) -> dict[str, int]:
    """Boxes drawn by the prediction layer, as "<run tag> <status>": count."""
    return cast(
        dict[str, int],
        session.page.evaluate(
            """() => {
                const out = {};
                for (const layer of window.__COPERCEIVE_STAGE__.predictions.children) {
                    for (const line of layer.children) {
                        const key = `${line.userData.runTag} ${line.userData.chip}`;
                        out[key] = (out[key] ?? 0) + line.geometry.attributes.position.count / 24;
                    }
                }
                return out;
            }"""
        ),
    )


def _pane(session: _Session, tag: str) -> list[list[str]]:
    """[kind, row, status, difference, letter] of each box in one pane of the split view."""
    boxes = session.page.locator(f"figure.comparison-pane[data-run={tag}] svg g")
    return [
        [
            boxes.nth(i).get_attribute("data-kind") or "",
            boxes.nth(i).get_attribute("data-row") or "",
            boxes.nth(i).get_attribute("data-status") or "",
            boxes.nth(i).get_attribute("data-difference") or "",
            boxes.nth(i).locator("text").text_content() or "",
        ]
        for i in range(boxes.count())
    ]


def _bin_cells(line: dict[str, Any], key: str) -> list[object]:
    runs = line["runs"]
    ap = [
        "no objects" if runs[side]["n_objects"] == 0 else runs[side]["ap"][key]["mean"]
        for side in ("a", "b")
    ]
    delta = line["delta_b_minus_a"][key]["mean"]
    classes = [line["differences"][kind] for kind in DIFFERENCES[:4]]
    return [runs["a"]["n_objects"], runs["b"]["n_objects"], *ap, delta, *classes]


def test_model_comparison_tables_equal_the_document_and_its_filter_and_split_view_draw_a_class(
    contributing: _Session, contribution_viewer: _ContributionViewer
) -> None:
    """Off until asked, and until run B is chosen it says to choose one. Then the class
    counts, each run's totals and the range and occlusion tables hold the document's
    numbers, with "no objects" for an empty bin; the legend gives each status a line and a
    letter. Choosing "Only A found" draws only those boxes in the 3D view and in both panes
    of the split view, each with its status letter; "Draw every box" and turning the block
    off draw everything again, and the block comes back on with no class chosen. The
    document is read once for the pair while the block stays on."""
    page = contributing.page
    other = CONTRIBUTION_RUNS["car-b"]
    document = _box_document(contribution_viewer, CONTRIBUTION_CLEAN, other)
    [output] = document["outputs"]
    assert (output["agent_id"], output["source"]) == ("ego", "fused")
    frame = next(item for item in output["frames"] if item["time_us"] == 0)

    toggle = page.get_by_role("switch", name="Show model comparison")
    assert toggle.get_attribute("aria-checked") == "false"
    toggle.focus()
    page.keyboard.press("Enter")
    note = page.locator(".comparison [role=status]")
    contributing.wait_for(lambda: "Choose run B" in note.inner_text(), "the run B note")
    contributing.wait_for(lambda: _drawn(contributing) != {}, "the prediction wires")
    page.locator("#prediction-compare").click()
    page.get_by_role("option", name=f"B: {other}", exact=True).click()
    contributing.wait_for(
        lambda: any(name.startswith("B ") for name in _drawn(contributing)), "run B's wires"
    )
    everything = _drawn(contributing)

    classes = page.locator("table.comparison-classes tbody tr")
    contributing.wait_for(lambda: classes.count() == len(DIFFERENCES), "the class table")
    assert f"Run A {CONTRIBUTION_CLEAN} against run B {other}" in note.inner_text()
    for index, kind in enumerate(DIFFERENCES):
        row = classes.nth(index)
        assert row.get_attribute("data-difference") == kind
        wanted = [frame["counts"]["differences"][kind], output["totals"]["differences"][kind]]
        assert _cells(row) == wanted, kind
    runs = page.locator("table.comparison-runs tbody tr")
    for index, side in enumerate(("a", "b")):
        totals = output["totals"][side]
        wanted = [totals[key] for key in ("tp", "fp", "miss", "ignored_gt")]
        assert _cells(runs.nth(index)) == wanted, side
    key = next(
        name
        for name in output["breakdowns"]["distance"][0]["runs"]["a"]["ap"]
        if float(name) == document["runs"]["a"]["display_threshold"]
    )
    for kind in ("distance", "occlusion"):
        rows = page.locator(f"table.comparison-{kind} tbody tr")
        lines = output["breakdowns"][kind]
        assert [rows.nth(i).get_attribute("data-bin") for i in range(rows.count())] == [
            line["bin"] for line in lines
        ]
        assert [_cells(rows.nth(i)) for i in range(rows.count())] == [
            _bin_cells(line, key) for line in lines
        ]
    empty = page.locator("table.comparison-occlusion td[data-value='no objects']")
    assert empty.count() > 0  # the fixture's boxes carry no visibility: only unknown has some
    legend = page.locator("ul[aria-label='Comparison status legend'] > li")
    assert "T TP solid line" in (legend.nth(0).text_content() or "")
    assert "M Miss short dashes" in (legend.nth(2).text_content() or "")
    assert legend.nth(0).locator("svg.line-sample").count() == 2

    # Only A found: A's true positives on those boxes and B's misses of them, nothing else.
    only_a = {box["row"] for box in frame["ground_truth"] if box["difference"] == "only_a"}
    found = [item["row"] for item in frame["predictions"]["a"] if item["gt_row"] in only_a]
    assert only_a and found, "the fixture has a box only run A finds"
    page.get_by_role("button", name="Only A found", exact=True).click()
    wanted = {"A tp": len(found), "B miss": len(only_a)}
    contributing.wait_for(lambda: _drawn(contributing) == wanted, "only those boxes")
    page.get_by_role("switch", name="Show run A and run B side by side").click()
    pane = page.locator("figure.comparison-pane[data-run=B] svg g")
    contributing.wait_for(lambda: pane.count() == len(only_a), "the split view")
    assert _pane(contributing, "A") == [
        ["prediction", str(row), "tp", "only_a", "T"] for row in found
    ]
    assert _pane(contributing, "B") == [
        ["gt", str(row), "miss", "only_a", "M"] for row in sorted(only_a)
    ]
    page.get_by_role("button", name="Draw every box").click()
    contributing.wait_for(lambda: _drawn(contributing) == everything, "every box again")
    page.get_by_role("button", name="Only A found", exact=True).click()
    contributing.wait_for(lambda: _drawn(contributing) == wanted, "the filter again")
    toggle.click()
    contributing.wait_for(lambda: _drawn(contributing) == everything, "every box when off")
    asked = [url for url in contributing.requests if "/box-comparison" in url]
    assert asked == [
        f"/api/scenes/{SCENE_CONTRIBUTION}/predictions/{CONTRIBUTION_CLEAN}/box-comparison"
        f"?compare={other}"
    ], asked
    # Turning the block off cleared the choice: on again, no class is chosen.
    toggle.click()
    contributing.wait_for(lambda: classes.count() == len(DIFFERENCES), "the class table again")
    pressed = page.locator("table.comparison-classes button[aria-pressed=true]")
    assert pressed.count() == 0
    assert _drawn(contributing) == everything
    toggle.click()


def test_the_paper_export_offers_run_a_beside_run_b_once_a_run_is_compared(
    contributing: _Session, contribution_viewer: _ContributionViewer
) -> None:
    """With Qualitative frames ticked the Paper panel has a "Run A beside run B" box. It is
    off, and disabled with the way to enable it while no run B is chosen. Ticked by keyboard
    it sends run B and the output shown, and the zip holds the two-run figures."""
    page = contributing.page
    other = CONTRIBUTION_RUNS["car-b"]
    export = ".top-actions button:has-text('Export')"
    page.click(export)
    page.wait_for_selector("div[role='dialog'] h2:has-text('Export')", timeout=5000)
    assert page.locator("#paper-both-runs").count() == 0
    page.check("#paper-qualitative")
    box = page.get_by_role("checkbox", name="Run A beside run B")
    note = page.locator("#paper-both-runs-note")
    assert box.is_disabled()
    assert not box.is_checked()
    assert "choose Run and Compare in the Predictions block" in (note.text_content() or "")
    page.keyboard.press("Escape")
    page.wait_for_selector("div[role='dialog'] h2:has-text('Export')", state="detached")

    page.locator("#prediction-compare").click()
    page.get_by_role("option", name=f"B: {other}", exact=True).click()
    contributing.wait_for(
        lambda: any(name.startswith("B ") for name in _drawn(contributing)), "run B's wires"
    )
    page.click(export)
    contributing.wait_for(box.is_enabled, "the box to be offered")
    assert f"{CONTRIBUTION_CLEAN} and {other}" in (note.text_content() or "")
    assert "output ego fused" in (note.text_content() or "")
    box.focus()
    page.keyboard.press("Space")
    assert box.is_checked()
    radius = page.get_by_role("textbox", name="Radius around the agent (m)")
    assert radius.input_value() == ""
    # The field keeps what is typed, says when it is no radius, and nothing is sent then.
    radius.fill("40")
    radius.select_text()
    problem = page.locator("#paper-both-runs-radius-error")
    for key, text, wrong in (("0", "0", True), (".", "0.", True), ("5", "0.5", False)):
        page.keyboard.press(key)
        contributing.wait_for(lambda count=int(wrong): problem.count() == count, f"at {text}")
        assert radius.input_value() == text
        assert page.locator("#export-paper").is_disabled() is wrong
    radius.fill("25")
    with page.expect_request(
        lambda request: request.method == "POST" and request.url.endswith("/export/paper")
    ) as sent:
        page.click("#export-paper")
    response = sent.value.response()
    assert response is not None and response.ok
    asked = cast(dict[str, object], sent.value.post_data_json)
    assert (asked["against"], asked["agent_id"], asked["source"]) == (other, "ego", "fused")
    assert asked["radius_m"] == 25
    path = cast(dict[str, str], response.json())["path"]
    with zipfile.ZipFile(contribution_viewer.scenes / path) as archive:
        names = set(archive.namelist())
    assert f"qualitative/{SCENE_CONTRIBUTION}_0_comparison.png" in names
    assert f"figures/comparison_{SCENE_CONTRIBUTION}.svg" in names


def test_the_paper_panel_exports_capsules_and_two_runs_together_and_each_alone(
    contributing: _Session, contribution_viewer: _ContributionViewer
) -> None:
    """Three exports from one open panel: with both choices and a radius, then with the
    capsules alone, then with run A beside run B alone and the radius emptied. A choice that
    is taken back leaves nothing behind in the next request, the zip or the panel."""
    page = contributing.page
    page.locator("#prediction-compare").click()
    page.get_by_role("option", name=f"B: {CONTRIBUTION_RUNS['car-b']}", exact=True).click()
    contributing.wait_for(
        lambda: any(name.startswith("B ") for name in _drawn(contributing)), "run B's wires"
    )
    page.click(".top-actions button:has-text('Export')")
    page.wait_for_selector("div[role='dialog'] h2:has-text('Export')", timeout=5000)
    page.check("#paper-qualitative")
    both_runs = page.locator("#paper-both-runs")
    contributing.wait_for(both_runs.is_enabled, "the two-run box to be offered")
    report = page.locator("#paper-capsule-report")
    figure = f"qualitative/{SCENE_CONTRIBUTION}_0_comparison.png"
    said = "Capsules: 0 runs with a capsule in the zip, 1 run without one."

    def export() -> tuple[set[str], bool, str]:
        """The optional fields sent, whether the zip has the two-run figure, the report."""
        with page.expect_request(
            lambda request: request.method == "POST" and request.url.endswith("/export/paper")
        ) as sent:
            page.click("#export-paper")
        response = sent.value.response()
        assert response is not None and response.ok
        contributing.wait_for(page.locator("#export-paper").is_enabled, "the export to finish")
        asked = cast(dict[str, object], sent.value.post_data_json)
        path = cast(dict[str, str], response.json())["path"]
        with zipfile.ZipFile(contribution_viewer.scenes / path) as archive:
            drawn = figure in archive.namelist()
        optional = {"against", "agent_id", "source", "radius_m", "capsules", "capsule_base_url"}
        return optional & set(asked), drawn, report.inner_text()

    both_runs.check()
    radius = page.get_by_role("textbox", name="Radius around the agent (m)")
    radius.fill("25")
    page.check("#paper-capsules")
    fields, drawn, text = export()
    assert fields == {"against", "agent_id", "source", "radius_m", "capsules"}
    assert drawn and said in text, text

    both_runs.uncheck()
    contributing.wait_for(lambda: radius.count() == 0, "the radius field to go")
    fields, drawn, text = export()
    assert fields == {"capsules"}
    assert not drawn and said in text, text

    page.uncheck("#paper-capsules")
    both_runs.check()
    radius.fill("")
    fields, drawn, text = export()
    assert fields == {"against", "agent_id", "source"}
    assert drawn and text == "", text


@pytest.fixture
def search_viewer_url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """A server of its own on its own copy of the scenes, for each test that uses it: the
    scene-search build route writes an index file into the served folder, which the other
    tests of this file must not find in the folder they share, and a test that starts from
    "no index yet" must be able to run again."""
    bundle = _bundle_dir()
    if bundle is None:
        _unavailable("no web bundle: set COPERCEIVE_WEB_DIST to a vite build directory")
    scenes, maps, predictions = _write_roots(tmp_path_factory.mktemp("search"))
    app = create_app(root=scenes, token=None, maps=maps, predictions=predictions, static=bundle)
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, name="viewer-search-e2e", daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started, "uvicorn did not start"
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)


def test_the_library_search_box_builds_the_index_and_opens_a_hit_at_its_time(
    browser: Browser, search_viewer_url: str
) -> None:
    """Scene search in the Library of a served page, by keyboard and in the dark theme: a
    search without an index builds nothing and says so, Build index builds it and runs the
    search again, and Enter on the hit opens that scene in the viewer at the first matching
    sample."""
    # The box's accessibility check is part of this test: without axe-core the test says so
    # (and fails where the browser tests are required) instead of passing without the check.
    axe_file = (
        Path(__file__).resolve().parents[1] / "web" / "node_modules" / "axe-core" / "axe.min.js"
    )
    if not axe_file.is_file():
        _unavailable(f"no axe-core at {axe_file}: run npm ci in web/")
    page = browser.new_page(viewport={"width": 1400, "height": 900}, color_scheme="dark")
    session = _Session(page, search_viewer_url)
    query = "sample.boxes[car] >= 1 and sample.time >= 2s"
    scenes = 2 + len(FILLER_SCENES)
    state = "fetch('api/scene-search/index').then((reply) => reply.json())"
    section = page.locator(".c-scene-search")
    try:
        page.goto(f"{search_viewer_url}/#/connect", wait_until="networkidle")
        box = page.get_by_role("textbox", name="Search scenes")
        box.wait_for(state="visible", timeout=10000)
        # A query is a formal text: no correction or capitals from the platform.
        assert box.get_attribute("autocorrect") == "off"
        assert box.get_attribute("autocapitalize") == "off"
        section.get_by_text("The scene index has not been built yet.").wait_for(timeout=10000)
        box.focus()
        page.keyboard.type(query)
        page.keyboard.press("Enter")
        section.get_by_text("Nothing was searched, because the scene index").wait_for(timeout=10000)
        before = cast(dict[str, dict[str, object]], page.evaluate(state))["index"]
        found = (before["state"], before["scenes_found"], before["scenes_indexed"])
        assert found == ("missing", scenes, 0), "a search never builds the index"

        build = section.get_by_role("button", name="Build index")
        build.focus()
        page.keyboard.press("Enter")
        section.get_by_text(f"1 of {scenes} scenes matches.").wait_for(timeout=30000)
        after = cast(dict[str, dict[str, object]], page.evaluate(state))["index"]
        assert (after["state"], after["scenes_indexed"]) == ("current", scenes)
        assert section.get_by_role("button", name="Build index").count() == 0
        hit = section.locator(".c-scene-hits button")
        assert hit.count() == 1
        words = hit.inner_text()
        for part in (SCENE_BARE, "10 matching samples", "First match at sample 20, 2000000 µs"):
            assert part in words, words

        # The build left the keyboard in the box: Search, the guide link, then the hit.
        in_box = "document.activeElement === document.querySelector('.c-scene-search-input')"
        assert page.evaluate(in_box), "the keyboard is in the box"
        for _ in range(3):
            page.keyboard.press("Tab")
        focused = cast(
            dict[str, str],
            page.evaluate(
                """() => {
                    const style = getComputedStyle(document.activeElement);
                    return {name: document.activeElement.className, outline: style.outlineStyle,
                            width: style.outlineWidth};
                }"""
            ),
        )
        assert focused["name"] == "c-scene-hit", focused
        assert focused["outline"] != "none" and focused["width"] != "0px", focused

        page.evaluate(axe_file.read_text(encoding="utf-8"))
        results = page.evaluate(
            """axe.run(document.querySelector('.c-scene-search'), {
                runOnly: {type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']}
            })"""
        )
        serious = [
            item
            for item in results.get("violations", [])
            if item.get("impact") in ("serious", "critical")
        ]
        assert serious == [], f"search box axe violations in the dark theme: {serious}"

        page.keyboard.press("Enter")
        session.wait_status(f"{SCENE_BARE} at 2000000 µs")
        assert session.slider("aria-valuenow") == 20
        session.wait_for(
            lambda: _hash(page).startswith(f"#/viewer?scene={SCENE_BARE}&time_us=2000000"),
            "the address to name the scene and the time of the hit",
        )
        assert session.errors == [], session.errors
    finally:
        page.close()


def test_plain_english_puts_the_model_query_in_the_box_and_searches_only_on_request(
    browser: Browser, search_viewer_url: str
) -> None:
    """The optional plain-English part of the search box on a served page, by keyboard and
    in the light and dark themes, against a made-up model server on 127.0.0.1: off until
    turned on, Translate puts the model's query into the query box with the keyboard there and
    runs no search, and the query runs only when the user, who may change it, presses Enter."""
    axe_file = (
        Path(__file__).resolve().parents[1] / "web" / "node_modules" / "axe-core" / "axe.min.js"
    )
    if not axe_file.is_file():
        _unavailable(f"no axe-core at {axe_file}: run npm ci in web/")
    model = FakeModel(lambda _seen: chat("```\nsample.boxes[car] >= 1 and sample.time >= 2s\n```"))
    page = browser.new_page(viewport={"width": 1400, "height": 900}, color_scheme="light")
    session = _Session(page, search_viewer_url)
    asked: list[tuple[str, str, str | None]] = []

    def record(request: Any) -> None:
        if "/api/scene-search" in request.url:
            asked.append((request.method, request.url.split("/api/", 1)[-1], request.post_data))

    page.on("request", record)
    section = page.locator(".c-scene-search")
    try:
        page.goto(f"{search_viewer_url}/#/connect", wait_until="networkidle")
        toggle = section.get_by_role("button", name="Describe in plain English")
        toggle.wait_for(state="visible", timeout=10000)
        assert toggle.get_attribute("aria-pressed") == "false"
        sentence = section.get_by_role("textbox", name="Describe the scenes")
        assert sentence.count() == 0, "off by default: no fields"
        toggle.focus()
        page.keyboard.press("Enter")
        sentence.wait_for(state="visible", timeout=10000)
        assert toggle.get_attribute("aria-pressed") == "true"
        sentence.fill("a car, two seconds in or later")
        server = section.get_by_role("textbox", name="Model server", exact=True)
        server.fill(model.endpoint)
        sentence.focus()
        page.keyboard.press("Enter")
        section.get_by_text("The model's query is in the search box.").wait_for(timeout=15000)
        box = section.get_by_role("textbox", name="Search scenes")
        query = "sample.boxes[car] >= 1 and sample.time >= 2s"
        assert box.input_value() == query
        # The query box is the input of the search form (the plain-English fields come first).
        in_box = "document.activeElement === document.querySelector('form[role=search] input')"
        assert page.evaluate(in_box), "the keyboard is in the query box"
        posts = [item for item in asked if item[0] == "POST"]
        assert [item[1] for item in posts] == ["scene-search/translate"], asked
        assert model.sent()["messages"][1]["content"] == "a car, two seconds in or later"

        page.evaluate(axe_file.read_text(encoding="utf-8"))

        def audit(theme: Literal["light", "dark"], shown: str) -> None:
            page.emulate_media(color_scheme=theme)
            page.wait_for_function(f"document.documentElement.dataset.theme === '{theme}'")
            results = page.evaluate(
                """axe.run(document.querySelector('.c-scene-search'), {
                    runOnly: {type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']}
                })"""
            )
            serious = [
                item
                for item in results.get("violations", [])
                if item.get("impact") in ("serious", "critical")
            ]
            assert serious == [], f"axe violations with {shown}, {theme} theme: {serious}"

        audit("light", "the fields and the words after a translation")
        audit("dark", "the fields and the words after a translation")
        # A refused address shows an alert, checked in both themes; the query box keeps its query.
        server.fill("http://localhost:1")
        sentence.focus()
        page.keyboard.press("Enter")
        section.get_by_role("alert").get_by_text("cannot be used").wait_for(timeout=15000)
        assert box.input_value() == query
        audit("dark", "a refusal")
        audit("light", "a refusal")

        # The user changes the query, then runs it: only now is there a search.
        box.focus()
        page.keyboard.press("End")
        page.keyboard.type(" and agents >= 1")
        page.keyboard.press("Enter")
        section.get_by_text("Nothing was searched, because the scene index").wait_for(timeout=10000)
        searches = [item for item in asked if item[:2] == ("POST", "scene-search")]
        assert len(searches) == 1, asked
        assert json.loads(searches[0][2] or "{}") == {"query": f"{query} and agents >= 1"}
        assert len(model.seen) == 1, "the search asked the model nothing"
        assert session.errors == [], session.errors
    finally:
        page.close()
        model.close()


# The dataset check in the Library (SceneCheckSection.tsx), in a page that plays the desktop
# app: the backend's commands and its progress event are answered by the script below, and
# the scene, the findings and the progress lines are the real CLI's for a scene on disk.
SCENE_CHECKED = "Town05-003"  # ten samples at 10 Hz; the vehicle jumps 100 m at sample 5
CHECK_TIMES = tuple(index * 100_000 for index in range(10))
CHECK_STOPPED = "The check was stopped. Nothing was saved."
SCENE_CHECK_DESKTOP_JS = r"""
(() => {
  const fixture = window.__SCENE_CHECK_FIXTURE__;
  const callbacks = new Map();
  const listeners = [];
  const invocations = [];
  const held = new Map();
  let nextId = 1;
  const emit = (event, payload) => {
    for (const listener of listeners.slice()) {
      const callback = callbacks.get(listener.handler);
      if (listener.event === event && callback) callback({ event, id: listener.id, payload });
    }
  };
  window.__SCENE_CHECK_TEST__ = { invocations };
  window.__COPERCEIVE_DESKTOP__ = true;
  window.__TAURI_EVENT_PLUGIN_INTERNALS__ = {
    unregisterListener: (_event, id) => {
      const index = listeners.findIndex((listener) => listener.id === id);
      if (index >= 0) listeners.splice(index, 1);
    },
  };
  window.__TAURI_INTERNALS__ = {
    transformCallback: (callback) => {
      const id = nextId++;
      callbacks.set(id, callback);
      return id;
    },
    unregisterCallback: (id) => callbacks.delete(id),
    metadata: { currentWindow: { label: "main" }, currentWebview: { label: "main" } },
    invoke: async (cmd, args) => {
      invocations.push({ cmd, args: args ?? null });
      if (cmd === "plugin:event|listen") {
        const id = nextId++;
        listeners.push({ id, event: args.event, handler: args.handler });
        return id;
      }
      if (cmd === "plugin:app|version") return "0.2.0";
      if (cmd === "get_persistent_state") {
        return {
          library_root: fixture.libraryRoot,
          welcome_card_dismissed: true,
          auto_download_updates: false,
          theme_override: fixture.theme,
        };
      }
      if (cmd === "get_storage_info") {
        return {
          library_root: fixture.libraryRoot,
          is_configured: true,
          volume_name: "Test",
          total_bytes: 50000000000,
          free_bytes: 25000000000,
          used_bytes: 1000000,
          scene_count: 1,
        };
      }
      if (cmd === "get_library_scenes") return [fixture.scene];
      // Lists the other screens read when the app starts: empty, as in test_desktop_a11y.py.
      if (["list_server_profiles", "dataset_catalog", "list_run_history"].includes(cmd)) return [];
      if (cmd === "list_pipeline_options") return [];
      if (cmd === "list_carla_maps") return { maps: [], root: fixture.libraryRoot };
      if (cmd === "library_scene_search" && args.request === "state") {
        // The search box asks for the index state: the served page's own answer.
        return await (await fetch(`${fixture.origin}/api/scene-search/index`)).json();
      }
      if (cmd === "read_scene_check") return fixture.kept;
      if (cmd === "check_scene") {
        const requestId = args.requestId;
        const holding = fixture.holdAfter !== null;
        const lines = holding ? fixture.lines.slice(0, fixture.holdAfter) : fixture.lines;
        for (const line of lines) {
          // One line at a time, as the app forwards them.
          await new Promise((resolve) => setTimeout(resolve, 20));
          emit("scene-check-progress", { ...line, requestId, kind: "scene-check", elapsedMs: 0 });
        }
        if (holding) {
          return await new Promise((_resolve, reject) => held.set(requestId, reject));
        }
        fixture.kept = {
          schema: "coperceive-scene-check-1",
          scene_path: args.scenePath,
          manifest_mtime_ms: 1,
          valid: fixture.valid,
          document: fixture.document,
        };
        return fixture.kept;
      }
      if (cmd === "cancel_cluster_command") {
        const reject = held.get(args.requestId);
        held.delete(args.requestId);
        if (reject) reject(fixture.stopped);
        return null;
      }
      if (cmd === "save_scene_check_report") {
        const folder = fixture.saveFolder;
        return {
          folder,
          json: `${folder}/coperceive-validate.json`,
          markdown: `${folder}/coperceive-validate.md`,
        };
      }
      if (cmd === "start_local") {
        return {
          origin: fixture.origin,
          token: "",
          server_version: "0.2.0",
          data_root: args.dataRoot,
          target_type: "local",
        };
      }
      return null;
    },
  };
})();
"""


def _check_scene() -> Scene:
    """A vehicle that stands still for five samples and then is 100 m further on."""
    poses = tuple(
        StampedPose(time_us, SE3.identity().translation(0.0 if index < 5 else 100.0, 0.0, 0.0))
        for index, time_us in enumerate(CHECK_TIMES)
    )
    box = SE3.identity()
    annotations = tuple(
        Annotation("vehicle", time_us, "1", "car", (8.0, 0.0, 0.8), (4.0, 2.0, 1.6), box, 1.0)
        for time_us in CHECK_TIMES
    )
    return Scene(
        schema_version=SCHEMA_VERSION,
        scene_id=SCENE_CHECKED,
        world_frame="ENU",
        clock=Clock("us", "scene check fixture, 10 Hz"),
        agents=(Agent("vehicle", AgentType.VEHICLE, poses),),
        sensors=(),
        annotations=annotations,
        objects=(),
    )


class _CheckedScene:
    """The served scene, and what the real CLI printed for it."""

    def __init__(self, url: str, folder: Path, lines: list[dict[str, Any]]) -> None:
        self.url = url
        self.folder = folder
        # Every progress line the app forwards: not `written` (its paths are gone when the
        # app's check returns) nor `result` (the check's return value), and no heartbeat.
        self.lines = [
            line
            for line in lines
            if line["event"] not in {"written", "result", "loading", "working"}
        ]
        self.document: dict[str, Any] = lines[-1]["document"]


@pytest.fixture(scope="module")
def checked_scene(tmp_path_factory: pytest.TempPathFactory) -> Iterator[_CheckedScene]:
    bundle = _bundle_dir()
    if bundle is None:
        _unavailable("no web bundle: set COPERCEIVE_WEB_DIST to a vite build directory")
    base = tmp_path_factory.mktemp("check")
    scenes = base / "scenes"
    folder = scenes / SCENE_CHECKED
    write_scene(_check_scene(), folder)
    (folder / "COMPLETE.json").write_text("{}\n", encoding="utf-8")
    # The command the app runs, with its reports written outside the scene.
    printed = io.StringIO()
    outputs = ["--json", str(base / "report.json"), "--markdown", str(base / "report.md")]
    with contextlib.redirect_stdout(printed):
        main(["validate", str(folder), "--progress-json", *outputs])
    lines = [json.loads(line) for line in printed.getvalue().splitlines()]
    assert lines[-1]["event"] == "result", lines[-1]
    app = create_app(root=scenes, token=None, static=bundle)
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, name="viewer-check-e2e", daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started, "uvicorn did not start"
    yield _CheckedScene(f"http://127.0.0.1:{port}", folder, lines)
    server.should_exit = True
    thread.join(timeout=10)


def _open_checking_library(
    browser: Browser,
    checked: _CheckedScene,
    theme: Literal["dark", "light"],
    hold_after: int | None,
    save_folder: Path,
) -> _Session:
    """The desktop Library on the checked scene, its kept check not there yet."""
    page = browser.new_page(viewport={"width": 1400, "height": 900}, color_scheme=theme)
    fixture = {
        "libraryRoot": str(checked.folder.parent),
        "theme": theme,
        "origin": checked.url,
        "scene": {
            "scene_id": SCENE_CHECKED,
            "path": str(checked.folder),
            "dataset": "synthetic",
            "size_bytes": 1000000,
            "agent_count": 1,
            "has_images": "none",
            "has_map": False,
            "is_complete": True,
            "is_valid": None,
            "has_thumbnail": False,
        },
        "kept": None,
        "lines": checked.lines,
        "holdAfter": hold_after,
        "document": checked.document,
        "valid": checked.document["summary"]["hard_failure_count"] == 0,
        "stopped": CHECK_STOPPED,
        "saveFolder": str(save_folder),
    }
    # One script: the order in which separate init scripts run is not defined.
    page.add_init_script(
        f"window.__SCENE_CHECK_FIXTURE__ = {json.dumps(fixture)};\n{SCENE_CHECK_DESKTOP_JS}"
    )
    session = _Session(page, checked.url)
    page.goto(f"{checked.url}/#/connect", wait_until="networkidle")
    try:
        page.locator(".c-scene-check").get_by_text("No kept result for the scene").wait_for(
            timeout=10000
        )
    except PlaywrightError as error:
        seen = page.evaluate(
            """() => ({
                hash: location.hash,
                mock: Boolean(window.__SCENE_CHECK_TEST__),
                calls: (window.__SCENE_CHECK_TEST__?.invocations ?? []).map((call) => call.cmd),
                body: document.body.innerText.slice(0, 1500),
            })"""
        )
        raise AssertionError(
            f"no dataset check section: {error}; page errors {session.errors}; page {seen}"
        ) from error
    return session


def _invocations(page: Page, command: str) -> list[dict[str, Any]]:
    calls = cast(list[dict[str, Any]], page.evaluate("window.__SCENE_CHECK_TEST__.invocations"))
    return [call["args"] for call in calls if call["cmd"] == command]


def _serious_axe(page: Page, selector: str) -> list[object]:
    axe_file = (
        Path(__file__).resolve().parents[1] / "web" / "node_modules" / "axe-core" / "axe.min.js"
    )
    if not axe_file.is_file():
        _unavailable(f"no axe-core at {axe_file}: run npm ci in web/")
    page.evaluate(axe_file.read_text(encoding="utf-8"))
    results = cast(
        dict[str, list[dict[str, object]]],
        page.evaluate(
            f"""axe.run(document.querySelector({json.dumps(selector)}), {{
                runOnly: {{type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']}}
            }})"""
        ),
    )
    return [
        item
        for item in results.get("violations", [])
        if item.get("impact") in ("serious", "critical")
    ]


def test_checking_a_scene_shows_the_clis_findings_by_check_saves_and_goes_to_a_warning(
    browser: Browser, checked_scene: _CheckedScene, tmp_path: Path
) -> None:
    """Check this scene by keyboard, in the dark theme: the result view lists exactly the
    findings of the CLI's document under its checks, the Library's flag follows, Save report
    asks the app for the files, and Go to opens the viewer at the warning's sample."""
    reports = tmp_path / "reports"
    session = _open_checking_library(browser, checked_scene, "dark", None, reports)
    page = session.page
    section = page.locator(".c-scene-check")
    try:
        save = section.get_by_role("button", name="Save report…")
        assert save.is_disabled(), "nothing to save before a check"
        check = section.get_by_role("button", name="Check this scene")
        check.focus()
        page.keyboard.press("Enter")
        findings = checked_scene.document["findings"]
        pose = [row for row in findings if row["check"] == "pose"]
        assert pose and len(pose) == len(findings), "the jump gives pose warnings only"
        heading = section.locator(".c-scene-check-heading")
        heading.first.wait_for(timeout=10000)
        assert [heading.nth(i).inner_text() for i in range(heading.count())] == [
            f"Pose sanity · {len(pose)}"
        ]
        # The listing is the CLI's document: its messages in its order, each with its level.
        messages = section.locator(".c-scene-check-message")
        assert [messages.nth(i).inner_text() for i in range(messages.count())] == [
            row["message"] for row in findings
        ]
        levels = section.locator(".c-scene-check-level")
        assert {levels.nth(i).inner_text() for i in range(levels.count())} == {"Warning"}
        quiet = section.locator(".c-scene-check-quiet").inner_text()
        assert quiet == (
            "No findings from Time sync and gaps, Cross-agent sync, Altitude, "
            "Cross-agent boxes, Coverage."
        )
        status = section.locator(".c-scene-check-status").inner_text()
        assert status == f"{len(pose)} warnings.", status
        # The app was listening before it asked for the check, and asked for this scene.
        calls = cast(list[dict[str, Any]], page.evaluate("window.__SCENE_CHECK_TEST__.invocations"))
        listens = [i for i, call in enumerate(calls) if call["cmd"] == "plugin:event|listen"]
        progress = [i for i in listens if calls[i]["args"]["event"] == "scene-check-progress"]
        asking = [i for i, call in enumerate(calls) if call["cmd"] == "check_scene"]
        assert progress and asking and progress[0] < asking[0], (progress, asking)
        (asked,) = _invocations(page, "check_scene")
        assert asked["scenePath"] == str(checked_scene.folder)
        assert isinstance(asked["requestId"], str) and asked["requestId"]
        page.locator(".library-badge", has_text="Valid ✓").wait_for(timeout=5000)

        # Save report names only the scene: the folder comes from the app's own dialog.
        save.focus()
        page.keyboard.press("Enter")
        section.get_by_text(
            f"Saved coperceive-validate.json and coperceive-validate.md in {reports}."
        ).wait_for(timeout=5000)
        assert _invocations(page, "save_scene_check_report") == [
            {"scenePath": str(checked_scene.folder)}
        ]

        serious = _serious_axe(page, ".c-scene-check")
        assert serious == [], f"dataset check axe violations in the dark theme: {serious}"

        # Go to the first listed warning: the viewer opens at its sample.
        time_us = int(pose[0]["time_us"])
        go = section.locator(".c-scene-check-goto").first
        assert go.inner_text() == f"Go to {time_us / 1_000_000:.1f} s"
        go.focus()
        page.keyboard.press("Enter")
        session.wait_for(
            lambda: len(_invocations(page, "start_local")) == 1, "the viewer to be started"
        )
        (started,) = _invocations(page, "start_local")
        assert started["dataRoot"] == str(checked_scene.folder)
        assert started["viewQuery"] == f"time_us={time_us}"
        session.wait_status(f"{SCENE_CHECKED} at {time_us} µs")
        assert session.slider("aria-valuenow") == CHECK_TIMES.index(time_us)
        assert session.errors == [], session.errors
    finally:
        page.close()


def test_cancel_stops_a_running_check_and_keeps_nothing(
    browser: Browser, checked_scene: _CheckedScene, tmp_path: Path
) -> None:
    """In the light theme: a check that is stopped at its third check is gone, the keyboard
    stays on the button, which turns back into Check this scene, and there is nothing to
    save."""
    # Every line up to the one that starts the third of the six checks.
    third = next(
        index
        for index, line in enumerate(checked_scene.lines)
        if line["event"] == "check" and line["index"] == 3
    )
    session = _open_checking_library(browser, checked_scene, "light", third + 1, tmp_path)
    page = session.page
    section = page.locator(".c-scene-check")
    try:
        button = section.get_by_role("button", name="Check this scene")
        button.focus()
        page.keyboard.press("Enter")
        section.get_by_text("Checking 3 of 6 checks…").wait_for(timeout=10000)
        focused = cast(str, page.evaluate("document.activeElement.textContent"))
        assert focused == "Cancel", "the keyboard stays on the button that turned into Cancel"
        assert section.get_by_role("button", name="Save report…").is_disabled()
        page.keyboard.press("Enter")
        section.get_by_text(CHECK_STOPPED).wait_for(timeout=5000)
        (asked,) = _invocations(page, "check_scene")
        assert _invocations(page, "cancel_cluster_command") == [{"requestId": asked["requestId"]}]
        assert section.get_by_role("alert").count() == 0, "a stop the user asked for is no error"
        assert section.locator(".c-scene-check-group").count() == 0
        status = section.locator(".c-scene-check-status").inner_text()
        assert status.startswith("No kept result for the scene as it is now"), status
        assert section.get_by_role("button", name="Save report…").is_disabled()
        focused = cast(str, page.evaluate("document.activeElement.textContent"))
        assert focused == "Check this scene"
        serious = _serious_axe(page, ".c-scene-check")
        assert serious == [], f"dataset check axe violations in the light theme: {serious}"
        assert session.errors == [], session.errors
    finally:
        page.close()


@pytest.fixture
def report_viewer_url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[str, Path]]:
    """A server of its own on a library folder with two dataset folders and their statistics
    (one label holds markup), and the folder."""
    bundle = _bundle_dir()
    if bundle is None:
        _unavailable("no web bundle: set COPERCEIVE_WEB_DIST to a vite build directory")
    root = tmp_path_factory.mktemp("report")
    for folder, label, scenes in (
        ("north", "north set", (known_scene(), agreeing_scene())),
        ("south", "south <b>set</b>", (known_scene(last_height=2.6),)),
    ):
        write_root(root / folder, *scenes)
        write_text(root / folder / SIDECAR, dump_stats(dataset_stats(root / folder, label=label)))
    app = create_app(root=root, token=None, static=bundle)
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, name="viewer-report-e2e", daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started, "uvicorn did not start"
    yield f"http://127.0.0.1:{port}", root
    server.should_exit = True
    thread.join(timeout=10)


def test_the_library_shows_the_dataset_report_in_a_frame_that_may_run_nothing_and_exports_it(
    browser: Browser, report_viewer_url: tuple[str, Path]
) -> None:
    """Compare datasets in the Library of a served page, by keyboard and in the dark theme:
    open the section, tick two documents (the first is the reference), show the report, and
    export it. The frame holds the page `coperceive dataset diff --html` writes, is sandboxed
    with no permission at all, and the app cannot reach into it."""
    axe_file = (
        Path(__file__).resolve().parents[1] / "web" / "node_modules" / "axe-core" / "axe.min.js"
    )
    if not axe_file.is_file():
        _unavailable(f"no axe-core at {axe_file}: run npm ci in web/")
    url, root = report_viewer_url
    expected = render_html(compare_stats([load_stats(root / "south"), load_stats(root / "north")]))
    # The frame's copy: its section links name the frame's own address; nothing else differs.
    sections = re.findall(r'href="#(s[0-9]+)"', expected)
    assert sections, "the report links to its sections"
    framed = expected.replace('href="#', 'href="about:srcdoc#')
    page = browser.new_page(viewport={"width": 1400, "height": 900}, color_scheme="dark")
    session = _Session(page, url)
    section = page.locator(".c-dataset-report")
    try:
        page.goto(f"{url}/#/connect", wait_until="networkidle")
        toggle = section.get_by_role("button", name="Show", exact=True)
        toggle.wait_for(state="visible", timeout=10000)
        assert "/api/dataset-stats" not in session.requests, "nothing is asked before it opens"
        toggle.focus()
        page.keyboard.press("Enter")
        documents = section.locator(".c-dataset-doc")
        documents.nth(1).wait_for(timeout=10000)
        assert documents.count() == 2
        assert "south <b>set</b>" in documents.nth(1).inner_text(), "a label is text, not markup"
        assert section.locator(".c-dataset-doc b").count() == 0
        boxes = section.locator(".c-dataset-doc input[type=checkbox]")
        # By keyboard: south first, so it is the reference.
        boxes.nth(1).focus()
        page.keyboard.press("Space")
        focused = cast(
            dict[str, str],
            page.evaluate(
                """() => {
                    const style = getComputedStyle(document.activeElement);
                    return {outline: style.outlineStyle, width: style.outlineWidth};
                }"""
            ),
        )
        assert focused["outline"] != "none" and focused["width"] != "0px", focused
        boxes.nth(0).focus()
        page.keyboard.press("Space")
        assert "Reference" in documents.nth(1).inner_text()
        assert "Compared, 2 of 2" in documents.nth(0).inner_text()
        section.get_by_role("button", name="Show report").click()
        frame = section.locator("iframe.c-dataset-report-frame")
        frame.wait_for(timeout=10000)
        assert frame.get_attribute("sandbox") == ""
        assert frame.get_attribute("src") is None
        assert frame.get_attribute("srcdoc") == framed
        inside = page.frame_locator("iframe.c-dataset-report-frame")
        inside.get_by_role("heading", name="Dataset comparison", level=1).wait_for(timeout=10000)
        assert inside.locator("b").count() == 0, "markup in a label stays text in the report"
        assert "south <b>set</b>" in inside.locator("body").inner_text()
        # An opaque origin of its own: the app's page cannot reach the frame's document.
        reach = "document.querySelector('.c-dataset-report-frame').contentDocument === null"
        assert page.evaluate(reach)
        # A link of "Where they differ most" scrolls the frame to its section and the frame
        # stays on the report: the deepest section, out of view until the click.
        content = frame.element_handle().content_frame()
        assert content is not None and content.url == "about:srcdoc", content
        last = max(sections, key=lambda anchor: int(anchor[1:]))
        target = inside.locator(f"h3#{last}")

        def in_view() -> bool:
            outer, box = frame.bounding_box(), target.bounding_box()
            assert outer is not None and box is not None
            return 0 <= box["y"] - outer["y"] < outer["height"]

        assert not in_view(), "the section starts out of view"
        inside.locator(f'a[href="about:srcdoc#{last}"]').click()
        deadline = time.monotonic() + 10
        while not (in_view() and content.url != "about:srcdoc") and time.monotonic() < deadline:
            page.wait_for_timeout(100)
        assert in_view(), "the link did not scroll the frame to its section"
        assert content.url == f"about:srcdoc#{last}", content.url
        assert inside.get_by_role("heading", name="Dataset comparison", level=1).count() == 1
        summary = "north set compared with south <b>set</b>, the reference."
        assert summary in section.locator(".c-dataset-report-summary").inner_text()

        with page.expect_download() as download:
            section.get_by_role("button", name="Export report…").click()
        saved = download.value
        assert saved.suggested_filename == "dataset-comparison.html"
        assert Path(saved.path()).read_bytes() == expected.encode("utf-8")

        page.evaluate(axe_file.read_text(encoding="utf-8"))
        results = page.evaluate(
            """axe.run(document.querySelector('.c-dataset-report'), {
                iframes: false,
                runOnly: {type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']}
            })"""
        )
        serious = [
            item
            for item in results.get("violations", [])
            if item.get("impact") in ("serious", "critical")
        ]
        assert serious == [], f"dataset report axe violations in the dark theme: {serious}"
        assert session.errors == [], session.errors
    finally:
        page.close()


LINK_PREFIX = "coperceive://open?"
LINK_HINT = (
    "A coperceive:// link opens the desktop app at this scene, sample and run,"
    " in this viewpoint and box colouring."
)


def _open_export(page: Page) -> None:
    page.click(".top-actions button:has-text('Export')")
    page.wait_for_selector(".dialog .link-bar", timeout=5000)


def _link_note(page: Page) -> str:
    return page.locator(".dialog .link-note").inner_text().strip()


def test_copy_link_puts_the_link_of_the_place_shown_on_the_clipboard(
    browser: Browser, noise_viewer_url: str
) -> None:
    """The Export dialog's "Copy link" writes the shared link of the place shown: the scene,
    the sample on screen, the run, its output and the compared run, then the viewpoint and
    the box colouring. It is the next stop of the Tab key after the dialog's Close button
    and is pressed with Enter, says "Link copied." in words, and the link's query is the
    viewer's own address of that place with the viewpoint and colouring behind it."""
    context = browser.new_context(
        viewport={"width": 1400, "height": 900},
        permissions=["clipboard-read", "clipboard-write"],
    )
    page = context.new_page()
    session = _Session(page, noise_viewer_url)
    place = (
        f"scene={SCENE_FULL}&time_us=200000&predictions={NOISE_RUN}"
        "&output=vehicle%7Cfused&compare=synthetic"
    )
    try:
        page.goto(f"{noise_viewer_url}/#/viewer?{place}", wait_until="networkidle")
        session.wait_status(f"{SCENE_FULL} at 200000 µs")
        session.wait_for(lambda: _hash(page) == f"#/viewer?{place}", "the address of the place")
        _open_export(page)
        button = page.locator(".dialog button.copy-link")
        assert button.count() == 1
        assert button.inner_text().strip() == "Copy link"
        assert button.get_attribute("type") == "button"
        assert button.is_enabled()
        note = page.locator(".dialog .link-note")
        assert note.get_attribute("role") == "status"
        assert _link_note(page) == LINK_HINT

        # Tab order inside the dialog: Close in its head, then Copy link, the first button
        # under the title.
        page.locator(".dialog").get_by_role("button", name="Close", exact=True).focus()
        page.keyboard.press("Tab")
        focused = cast(str, page.evaluate("() => document.activeElement?.className ?? ''"))
        assert "copy-link" in focused.split(), focused
        page.keyboard.press("Enter")
        session.wait_for(lambda: _link_note(page) == "Link copied.", "the words Link copied.")
        copied = cast(str, page.evaluate("() => navigator.clipboard.readText()"))
        assert copied == f"{LINK_PREFIX}{place}&viewpoint=orbit&color_by=agent"

        # Closing the dialog forgets the note: the next visit starts with the hint.
        page.keyboard.press("Escape")
        session.wait_for(lambda: page.locator(".dialog").count() == 0, "the dialog to close")

        # While it plays the address names no time; the link still names the sample on screen.
        _set_hash(page, f"scene={SCENE_BARE}&time_us=0")
        session.wait_status(f"{SCENE_BARE} at 0 µs")
        if page.locator("button[aria-label=Loop][aria-pressed=true]").count() == 0:
            page.locator("button[aria-label=Loop]").click()
        page.evaluate("() => navigator.clipboard.writeText('')")
        page.locator("button[aria-label=Play]").click()
        bare = f"#/viewer?scene={SCENE_BARE}"
        session.wait_for(
            lambda: _hash(page).startswith(bare) and "time_us" not in _hash(page),
            "the address without a time while playing",
        )
        _open_export(page)
        assert _link_note(page) == LINK_HINT
        button.click()
        session.wait_for(lambda: _link_note(page) == "Link copied.", "the second copy")
        playing = cast(str, page.evaluate("() => navigator.clipboard.readText()"))
        wanted = rf"coperceive://open\?scene={SCENE_BARE}&time_us=[0-9]+(&[A-Za-z0-9._~%&=-]+)?"
        assert re.fullmatch(wanted, playing), playing
        assert "time_us" not in _hash(page)
        assert page.locator("button[aria-label=Pause]").count() == 1, "still playing"
        assert session.errors == [], session.errors
    finally:
        context.close()


def test_copy_link_shows_the_link_when_the_clipboard_refuses(
    browser: Browser, viewer_url: str
) -> None:
    """A clipboard that refuses is said in words beside the button, with the link to select
    and copy by hand; nothing claims a copy."""
    page = browser.new_page(viewport={"width": 1400, "height": 900})
    session = _Session(page, viewer_url)
    page.add_init_script(
        """(() => {
            const refuse = { writeText: () => Promise.reject(new Error("refused")) };
            Object.defineProperty(navigator, "clipboard", { value: refuse, configurable: true });
            document.execCommand = () => false;
        })();"""
    )
    try:
        session.open()
        session.wait_for(lambda: f"scene={SCENE_FULL}" in _hash(page), "the address of the scene")
        _open_export(page)
        page.locator(".dialog button.copy-link").click()
        session.wait_for(lambda: _link_note(page) != LINK_HINT, "the note to change")
        text = _link_note(page)
        assert text.startswith("The link couldn't be put on the clipboard."), text
        assert "Select it here and copy it yourself:" in text, text
        assert f"{LINK_PREFIX}scene={SCENE_FULL}&time_us=" in text, text
        assert "Link copied" not in text
        assert session.errors == [], session.errors
    finally:
        page.close()


def test_a_place_names_its_viewpoint_colouring_and_camera_and_a_link_carries_them(
    browser: Browser, viewer_url: str
) -> None:
    """`viewpoint`, `color_by` and `camera` in the address are applied with the scene's
    summary, as its time is; what the scene does not have is said in the status line and the
    viewer keeps its own choice. The address then leaves them out, and "Copy link" writes
    the ones on screen after the place."""
    context = browser.new_context(
        viewport={"width": 1400, "height": 900},
        permissions=["clipboard-read", "clipboard-write"],
    )
    page = context.new_page()
    session = _Session(page, viewer_url)
    colour = "[role=group][aria-label='Colour by'] button"
    camera_view = "button[aria-label='Camera viewpoint (5)']"

    def pressed(selector: str, text: str | None = None) -> bool:
        button = page.locator(selector, has_text=text) if text else page.locator(selector)
        return button.count() == 1 and button.get_attribute("aria-pressed") == "true"

    try:
        view = "viewpoint=camera&color_by=class&camera=vehicle%2Fcam_rear"
        page.goto(
            f"{viewer_url}/#/viewer?scene={SCENE_FULL}&time_us=200000&{view}",
            wait_until="networkidle",
        )
        session.wait_status(f"{SCENE_FULL} at 200000 µs")
        session.wait_for(lambda: pressed(camera_view), "the Camera viewpoint")
        session.wait_for(lambda: pressed(colour, "Class"), "colour by class")
        assert "This scene has no" not in session.status()
        session.wait_for(lambda: "viewpoint" not in _hash(page), "the address without them")
        assert "camera=" not in _hash(page) and "color_by" not in _hash(page)

        _open_export(page)
        page.locator(".dialog button.copy-link").click()
        session.wait_for(lambda: _link_note(page) == "Link copied.", "the copy")
        copied = cast(str, page.evaluate("() => navigator.clipboard.readText()"))
        assert copied.startswith(f"{LINK_PREFIX}scene={SCENE_FULL}&time_us=200000"), copied
        assert copied.endswith(f"&{view}"), copied
        page.keyboard.press("Escape")
        session.wait_for(lambda: page.locator(".dialog").count() == 0, "the dialog to close")

        # Another scene, without a UAV and without Seen by data: both are said, and the
        # viewpoint and the colouring stay as they were.
        _set_hash(page, f"scene={SCENE_BARE}&viewpoint=drone&color_by=seen")
        session.wait_status("This scene has no Drone viewpoint, so the viewer keeps its own.")
        session.wait_status(
            "This scene has no Seen by data, so the boxes keep the viewer's colouring."
        )
        assert pressed(camera_view)
        assert pressed(colour, "Class")

        # In the scene shown, without a reload; a camera the scene does not have is said.
        page.evaluate("window.__SAME_PAGE__ = true")
        _set_hash(page, f"scene={SCENE_BARE}&viewpoint=bird&color_by=agent")
        session.wait_for(
            lambda: pressed('button[aria-label="Bird\'s-eye viewpoint (2)"]'), "Bird's-eye"
        )
        session.wait_for(lambda: pressed(colour, "Agent"), "colour by agent")
        assert "This scene has no" not in session.status()
        _set_hash(page, f"scene={SCENE_BARE}&viewpoint=camera&camera=vehicle%2Fno_such")
        session.wait_status(
            "This scene does not have the camera that was asked for, so the Camera"
            " viewpoint shows the camera chosen in the viewer."
        )
        # The note never repeats the camera text of the place.
        assert "no_such" not in session.status()
        assert pressed(camera_view)
        # A camera without the Camera viewpoint is no part of a place: it is ignored.
        _set_hash(page, f"scene={SCENE_BARE}&viewpoint=orbit&camera=vehicle%2Fno_such")
        session.wait_for(lambda: pressed("button[aria-label='Orbit viewpoint (1)']"), "Orbit")
        assert "no_such" not in session.status()
        assert page.evaluate("window.__SAME_PAGE__") is True
        assert session.errors == [], session.errors
    finally:
        context.close()


CAPSULE_RUN = "synthetic"  # the evaluated run of the usual roots
PLAIN_RUN = "plain-run"  # the same boxes, no capsule, not made by coperceive model run
NO_SPEC_RUN = "no-spec-run"  # the same boxes, no capsule, a model run without a job spec
EDITED_RUN = "edited-run"  # a capsule changed after it was written


def _run_capsule(run_id: str) -> dict[str, Any]:
    """The synthetic capsule of ``tests/test_repro_capsule.py`` as the capsule of ``run_id``."""
    document = synthetic_capsule()
    document["run"]["run_id"] = run_id
    document["job"]["run_id"] = run_id
    document["experiment"]["id"] = experiment_id(document["experiment"])
    document["id"] = card_id(document)
    return document


def _pinned_home() -> Path:
    return Path("/home/zz9999")


@dataclass(frozen=True)
class _CapsuleViewer:
    url: str
    capsule: dict[str, Any]
    sha256: str
    scenes: Path
    predictions: Path


@pytest.fixture
def capsule_viewer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_CapsuleViewer]:
    """The usual roots, with a capsule beside the evaluated run, two more runs of the same
    boxes without one (one without provenance, one with provenance but no job spec) and a
    fourth whose capsule was edited. The card check's leak scan reads this machine's
    account and host names, so they are pinned. Its own server."""
    bundle = _bundle_dir()
    if bundle is None:
        _unavailable("no web bundle: set COPERCEIVE_WEB_DIST to a vite build directory")
    monkeypatch.setattr(getpass, "getuser", lambda: "zz9999")
    monkeypatch.setattr(socket, "gethostname", lambda: "node042.cluster.example")
    monkeypatch.setattr(socket, "getfqdn", lambda: "node042.cluster.example")
    monkeypatch.setattr(Path, "home", staticmethod(_pinned_home))
    monkeypatch.setenv("USER", "zz9999")
    monkeypatch.setenv("LOGNAME", "zz9999")
    scenes, maps, predictions = _write_roots(tmp_path)
    meta, boxes = synthetic_predictions(_full_scene())
    rows = tuple(replace(b, scene_id=SCENE_FULL) for b in boxes)
    provenance = {"plugin": "synthetic-plugin", "model": "fusion-a"}
    for run_id in (PLAIN_RUN, NO_SPEC_RUN, EDITED_RUN):
        made = provenance if run_id == NO_SPEC_RUN else None
        write_run(predictions, run_id, replace(meta, run_id=run_id, provenance=made), rows)
        report = evaluate_run(
            scenes, predictions, run_id, DEFAULT_CONFIG, created_utc="2026-10-17T00:00:00Z"
        )
        assert report.evaluated == (SCENE_FULL,), report
    document = _run_capsule(CAPSULE_RUN)
    text = card_text(document)
    (predictions / CAPSULE_RUN / "capsule.json").write_text(text, encoding="utf-8")
    edited = _run_capsule(EDITED_RUN)
    edited["run"]["counts"]["frames_run"] += 1
    (predictions / EDITED_RUN / "capsule.json").write_text(card_text(edited), encoding="utf-8")
    app = create_app(root=scenes, token=None, maps=maps, predictions=predictions, static=bundle)
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, name="viewer-capsule-e2e", daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started, "uvicorn did not start"
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    yield _CapsuleViewer(f"http://127.0.0.1:{port}", document, digest, scenes, predictions)
    server.should_exit = True
    thread.join(timeout=10)


def _capsule_axe_in_both_themes(page: Page, shown: str) -> None:
    """The accessibility checks on the Capsule fold, in the light and the dark theme."""
    for theme in ("light", "dark"):
        page.emulate_media(color_scheme=theme)
        page.wait_for_function(f"document.documentElement.dataset.theme === '{theme}'")
        serious = _serious_axe(page, "details.pred-capsule")
        assert serious == [], (shown, theme, serious)
    page.emulate_media(color_scheme="light")


def _choose_run(page: Page, session: _Session, run_id: str) -> None:
    run = page.locator("#prediction-run")
    run.click()
    page.get_by_role("option", name=run_id, exact=True).click()
    session.wait_for(lambda: run.inner_text().strip() == run_id, f"the run {run_id}")


def test_the_predictions_panel_shows_the_runs_capsule_and_says_when_there_is_none(
    browser: Browser, capsule_viewer: _CapsuleViewer
) -> None:
    """Capsule is closed and asks nothing until it is opened from the keyboard. It then
    shows the run's capsule.json in plain language: the model, the job, the pooled scores
    and the file's sha256 are the file's. A run without a capsule shows the command the
    exporter accepts for that run and no alert: a version 1 card for a run not made by
    coperceive model run, --allow-no-job-spec for a model run without a job spec. A capsule
    edited after it was written is an alert that says why. Each of the three passes the
    accessibility checks in both themes."""
    page = browser.new_page(viewport={"width": 1400, "height": 900})
    session = _Session(page, capsule_viewer.url)
    try:
        session.open()
        run = page.locator("#prediction-run")
        session.wait_for(lambda: run.count() == 1, "the run menu")
        _choose_run(page, session, CAPSULE_RUN)
        fold = page.locator("details.pred-capsule")
        session.wait_for(lambda: fold.count() == 1, "the Capsule fold")
        assert fold.get_attribute("open") is None
        assert not [url for url in session.requests if url.endswith("/capsule")]

        fold.locator("summary").focus()
        page.keyboard.press("Enter")
        headings = fold.locator("h4")
        session.wait_for(lambda: headings.count() >= 5, "the capsule's sections")
        assert [headings.nth(i).inner_text() for i in range(5)] == [
            "What ran",
            "On what data",
            "Which code",
            "Fingerprints",
            "Results",
        ]
        text = fold.inner_text()
        capsule = capsule_viewer.capsule
        model = capsule["experiment"]["model"]
        assert (
            f"Model {model['key']} of the {model['plugin']} plugin, "
            f"version {model['plugin_version']}." in text
        ), text
        job = capsule["run"]["scheduler"]["job_id"]
        assert f"Slurm job {job} on {capsule['run']['hardware']['gpu']}." in text, text
        pooled = next(
            row
            for row in capsule["results"]["summary"]["rows"]
            if row["agent_id"] is None and row["source"] is None
        )
        scores = ", ".join(
            f"{score['map_all']:.3f} at BEV IoU {score['threshold']}" for score in pooled["scores"]
        )
        assert f"Mean AP over all classes and outputs: {scores}." in text, text
        assert f"sha256 {capsule_viewer.sha256[:12]}" in text, text
        assert "It records the planned job" in text, text
        assert "are not compared with the run's current scores" in text, text
        assert fold.locator("[role=alert]").count() == 0
        _capsule_axe_in_both_themes(page, "a capsule")
        asked = [url for url in session.requests if url.endswith("/capsule")]
        assert asked == [f"/api/predictions/{CAPSULE_RUN}/capsule"], asked

        _choose_run(page, session, PLAIN_RUN)
        command = fold.locator("pre code")
        session.wait_for(lambda: command.count() == 1, "the command for a run without one")
        assert command.inner_text() == (
            f"coperceive repro export {PLAIN_RUN} --root SCENES --predictions "
            f"PREDICTIONS --out PREDICTIONS/{PLAIN_RUN}/capsule.json"
        )
        said = fold.inner_text()
        assert "This run has no capsule, and it cannot have one" in said, said
        assert "A version 1 repro card describes it instead." in said, said
        assert fold.locator("[role=alert]").count() == 0
        assert fold.locator("h4").count() == 0
        _capsule_axe_in_both_themes(page, "the command for a run not made by model run")

        _choose_run(page, session, NO_SPEC_RUN)
        session.wait_for(
            lambda: command.count() == 1 and NO_SPEC_RUN in command.inner_text(),
            "the command for a model run without a job spec",
        )
        assert command.inner_text() == (
            f"coperceive repro export {NO_SPEC_RUN} --capsule --root SCENES --predictions "
            f"PREDICTIONS --allow-no-job-spec --out PREDICTIONS/{NO_SPEC_RUN}/capsule.json"
        )
        said = fold.inner_text()
        assert "no job spec where planning writes one" in said, said
        assert fold.locator("[role=alert]").count() == 0

        _choose_run(page, session, EDITED_RUN)
        alert = fold.locator("[role=alert]")
        session.wait_for(lambda: alert.count() == 1, "the refusal of an edited capsule")
        said = alert.inner_text()
        assert said.startswith("The capsule cannot be shown. capsule.json in the run folder"), said
        assert "the file was changed after it was written" in said, said
        assert fold.locator("h4").count() == 0
        _capsule_axe_in_both_themes(page, "the refusal of an edited capsule")
        assert session.errors == [], session.errors
    finally:
        page.close()


def test_the_capsule_of_a_run_left_is_never_shown_when_its_answer_comes_late(
    browser: Browser, capsule_viewer: _CapsuleViewer
) -> None:
    """The fold is open on one run while the server still answers for it, and another run
    is chosen. The panel shows the second run's capsule only: the first answer, a refusal,
    is dropped when it arrives. Asked again later, the first run's refusal is shown."""
    page = browser.new_page(viewport={"width": 1400, "height": 900})
    session = _Session(page, capsule_viewer.url)
    held: list[Route] = []

    def hold(route: Route) -> None:
        held.append(route)

    try:
        page.route(f"**/api/predictions/{EDITED_RUN}/capsule", hold)
        session.open()
        session.wait_for(lambda: page.locator("#prediction-run").count() == 1, "the run menu")
        _choose_run(page, session, EDITED_RUN)
        fold = page.locator("details.pred-capsule")
        session.wait_for(lambda: fold.count() == 1, "the Capsule fold")
        fold.locator("summary").click()
        session.wait_for(lambda: len(held) == 1, "the first run's capsule to be asked for")
        assert fold.locator("[role=status]").inner_text() == "Reading the run's capsule…"

        _choose_run(page, session, CAPSULE_RUN)
        headings = fold.locator("h4")
        session.wait_for(lambda: headings.count() >= 5, "the second run's capsule")
        try:
            held[0].continue_()  # the answer for the run left behind, if it is still wanted
        except PlaywrightError:
            pass  # the page let that request go when the run changed
        page.wait_for_timeout(500)
        assert fold.locator("[role=alert]").count() == 0
        assert headings.count() >= 5
        assert f"sha256 {capsule_viewer.sha256[:12]}" in fold.inner_text()

        page.unroute(f"**/api/predictions/{EDITED_RUN}/capsule")
        _choose_run(page, session, EDITED_RUN)
        alert = fold.locator("[role=alert]")
        session.wait_for(lambda: alert.count() == 1, "the first run's refusal, asked again")
        assert "the file was changed after it was written" in alert.inner_text()
        assert session.errors == [], session.errors
    finally:
        page.close()


# --- Edit boxes (annotation patches in the viewer) ------------------------------------
# One parked vehicle at (2, 0, 0), unturned, with three boxes at 0 µs: car 7 stored in the
# world frame, car 8 stored in the vehicle's body frame (so a world-frame edit is converted)
# and a cone without a track id. Every number is made up for the fixture.
SCENE_EDIT = "Edit-000"
EDIT_CAR_7 = (6.0, -1.8, 0.75)
EDIT_CAR_8_BODY = (4.0, 3.0, 0.75)  # (6, 3, 0.75) in the world
EDIT_CONE = (8.0, -7.0, 0.5)


def _edit_scene() -> Scene:
    times = (0, 100_000)
    parked = SE3.identity().translation(2.0, 0.0, 0.0)
    vehicle = Agent("vehicle", AgentType.VEHICLE, tuple(StampedPose(t, parked) for t in times))

    def box(
        time_us: int,
        track: str | None,
        category: str,
        center: tuple[float, float, float],
        frame: BoxFrame = BoxFrame.WORLD,
    ) -> Annotation:
        size = (4.0, 1.8, 1.5) if category == "car" else (0.5, 0.5, 1.0)
        return Annotation(
            "vehicle", time_us, track, category, center, size, SE3.identity(), None, frame
        )

    return Scene(
        schema_version=SCHEMA_VERSION,
        scene_id=SCENE_EDIT,
        world_frame="ENU",
        clock=Clock("us", "edit fixture, 10 Hz"),
        agents=display_names((vehicle,)),
        sensors=(Sensor("lidar_top", "vehicle", Modality.LIDAR, SE3.identity()),),
        annotations=(
            box(0, "7", "car", EDIT_CAR_7),
            box(0, "8", "car", EDIT_CAR_8_BODY, BoxFrame.BODY),
            box(0, None, "cone", EDIT_CONE),
            box(100_000, "7", "car", (7.0, -1.8, 0.75)),
        ),
        objects=(),
    )


@dataclass
class _EditViewer:
    url: str
    scenes: Path
    scene_id: str = SCENE_EDIT

    @property
    def patch(self) -> Path:
        return self.scenes / "annotation-patches" / self.scene_id / "review-1.json"

    def log(self) -> list[dict[str, object]]:
        document = cast(dict[str, object], read_document(self.patch))
        return cast(list[dict[str, object]], document["log"])


@pytest.fixture
def edit_viewer(tmp_path: Path) -> Iterator[_EditViewer]:
    """A server over the edit scene, as :func:`_serve_edits` sets it up."""
    yield from _serve_edits(tmp_path, _edit_scene())


def _serve_edits(tmp_path: Path, scene: Scene, *others: Scene) -> Iterator[_EditViewer]:
    """A server over ``scene`` with two patches beside it: review-1, empty, and old,
    started for boxes that the scene no longer has. ``others`` have no patch."""
    scenes = tmp_path / "scenes"
    write_scene(scene, scenes / SCENE_EDIT)
    (scenes / SCENE_EDIT / "COMPLETE.json").write_text("{}\n", encoding="utf-8")
    for other in others:
        write_scene(other, scenes / other.scene_id)
        (scenes / other.scene_id / "COMPLETE.json").write_text("{}\n", encoding="utf-8")
    create_patch(scenes, scene, "review-1")
    stale = new_patch(scene, "old")
    cast(dict[str, object], stale["scene"])["annotations_sha256"] = "0" * 64
    (scenes / "annotation-patches" / SCENE_EDIT / "old.json").write_text(
        json.dumps(stale), encoding="utf-8"
    )
    yield from _serve_scenes(scenes, SCENE_EDIT)


def _serve_scenes(scenes: Path, scene_id: str) -> Iterator[_EditViewer]:
    """A server over ``scenes``, which holds ``scene_id`` and its patch review-1."""
    bundle = _bundle_dir()
    if bundle is None:
        _unavailable("no web bundle: set COPERCEIVE_WEB_DIST to a vite build directory")
    app = create_app(root=scenes, token=None, static=bundle)
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, name="viewer-edit-e2e", daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started, "uvicorn did not start"
    yield _EditViewer(f"http://127.0.0.1:{port}", scenes, scene_id)
    server.should_exit = True
    thread.join(timeout=10)


def _propagate_scene(last_us: int = 400_000) -> Scene:
    """The edit scene's id with four agents, a sample every 100000 µs. The vehicle ``ego``,
    at (2, 0, 0) turned 90 degrees, has track 7 at 0, 300000 and ``last_us`` µs; ``mast`` has
    it at 0 µs too. ``uav`` and ``other`` have no box; ``uav`` has no pose after 100000 µs."""
    every = tuple(range(0, last_us + 1, 100_000))
    turned = SE3.from_rpy_deg(0.0, 0.0, 90.0).translation(2.0, 0.0, 0.0)

    def agent(name: str, kind: AgentType, pose: SE3, times: tuple[int, ...] = every) -> Agent:
        return Agent(name, kind, tuple(StampedPose(t, pose) for t in times))

    def box(name: str, time_us: int, center: tuple[float, float, float]) -> Annotation:
        size = (4.0, 1.8, 1.5)
        return Annotation(name, time_us, "7", "car", center, size, SE3.identity(), None)

    annotations = (
        box("ego", 0, (6.0, 1.0, 0.75)),
        box("ego", 300_000, (9.5, 1.0, 0.75)),
        box("ego", last_us, (10.0, 3.0, 0.75)),
        box("mast", 0, (5.0, 0.0, -3.0)),
    )
    agents = (
        agent("ego", AgentType.VEHICLE, turned),
        agent("other", AgentType.VEHICLE, SE3.identity().translation(12.0, 3.0, 0.0)),
        agent("uav", AgentType.UAV, SE3.identity().translation(0.0, 0.0, 20.0), every[:2]),
        agent("mast", AgentType.INFRASTRUCTURE, SE3.identity().translation(-4.0, 6.0, 4.0)),
    )
    return Scene(
        schema_version=SCHEMA_VERSION,
        scene_id=SCENE_EDIT,
        world_frame="ENU",
        clock=Clock("us", "propagation fixture, 10 Hz"),
        agents=display_names(agents),
        sensors=(Sensor("lidar_top", "ego", Modality.LIDAR, SE3.identity()),),
        annotations=annotations,
        objects=shared_objects(annotations),
    )


@pytest.fixture
def propagate_viewer(tmp_path: Path) -> Iterator[_EditViewer]:
    """A server over the four-agent scene, as :func:`_serve_edits` sets it up."""
    yield from _serve_edits(tmp_path, _propagate_scene())


@pytest.fixture
def long_track_viewer(tmp_path: Path) -> Iterator[_EditViewer]:
    """The same with 31 samples, 29 of them between the first and the last box of track 7."""
    yield from _serve_edits(tmp_path, _propagate_scene(3_000_000))


def _queue_scene() -> Scene:
    """The disagreement fixture's five records under the edit scene's id, with a third agent
    that labels nothing, and a box of ``b`` at 300000 µs, where no agent has a pose."""
    scene = disagreement_scene(SCENE_EDIT)
    quiet = replace(scene.agents[0], agent_id="c")
    late = replace(scene.annotations[-1], time_us=300_000)
    return replace(
        scene,
        agents=display_names((*scene.agents, quiet)),
        annotations=(*scene.annotations, late),
    )


@pytest.fixture
def queue_viewer(tmp_path: Path) -> Iterator[_EditViewer]:
    """A server over the scene with six records, as :func:`_serve_edits` sets it up."""
    yield from _serve_edits(tmp_path, _queue_scene())


def _scene_files(viewer: _EditViewer) -> dict[str, bytes]:
    root = viewer.scenes / SCENE_EDIT
    files = (path for path in root.rglob("*") if path.is_file())
    return {str(path.relative_to(root)): path.read_bytes() for path in files}


def _open_edit_page(browser: Browser, viewer: _EditViewer, *, editing: bool | None) -> _Session:
    """The viewer with the setting on and the card shown, with it off, or (None) as it is for
    somebody who never touched it."""
    page = browser.new_page(viewport={"width": 1400, "height": 900}, reduced_motion="reduce")
    if editing is not None:
        state = json.dumps({"annotation_editing": editing})
        page.add_init_script(f"window.__COPERCEIVE_INITIAL_STATE__ = {state};")
    session = _Session(page, viewer.url)
    page.goto(f"{viewer.url}/#/viewer", wait_until="networkidle")
    session.wait_status(f"{viewer.scene_id} at 0 µs")
    if editing:
        _press(session, "Show")
    return session


def _edit_card(session: _Session) -> Locator:
    return session.page.locator("section[aria-label='Edit boxes']")


def _choose_box(session: _Session, starts: str) -> None:
    """Choose the box whose option text starts with ``starts`` in the panel's box list."""
    select = _edit_card(session).get_by_label("Box at this sample")
    session.wait_for(
        lambda: any(text.startswith(starts) for text in _box_options(session)),
        f"a box {starts!r} in the list",
    )
    options = select.locator("option")
    for index in range(options.count()):
        if options.nth(index).inner_text().startswith(starts):
            select.select_option(value=options.nth(index).get_attribute("value"))
            return
    raise AssertionError(f"no box {starts!r}")


def _field(session: _Session, form: str, name: str) -> Locator:
    return _edit_card(session).locator(f"form[aria-label='{form}'] input[name='{name}']")


def _history(session: _Session) -> list[str]:
    rows = _edit_card(session).locator("ol.edit-history > li")
    return [rows.nth(i).inner_text() for i in range(rows.count())]


def _box_options(session: _Session) -> list[str]:
    select = _edit_card(session).get_by_label("Box at this sample")
    return select.locator("option").all_inner_texts()


def _chosen_box(session: _Session) -> str:
    select = _edit_card(session).get_by_label("Box at this sample")
    return select.locator("option:checked").inner_text()


def _press(session: _Session, name: str) -> None:
    """Click the card's button once it can act: while a request is on its way the card marks
    its buttons aria-disabled (they keep focus), so wait for that to clear first."""
    button = _edit_card(session).get_by_role("button", name=name, exact=True)
    session.wait_for(lambda: button.get_attribute("aria-disabled") != "true", f"{name} ready")
    button.click()


def _focused(locator: Locator) -> bool:
    return bool(locator.evaluate("element => element === document.activeElement"))


def _wait_listed(session: _Session) -> None:
    opener = _edit_card(session).get_by_role("button", name="Open review-1")
    session.wait_for(lambda: opener.count() == 1, "the scene's patches listed")


def _wait_entries(session: _Session, viewer: _EditViewer, count: int) -> None:
    session.wait_for(
        lambda: len(viewer.log()) == count and len(_history(session)) == count,
        f"{count} entries in the file and the history list",
    )


def test_box_editing_is_there_by_default_and_asks_for_no_patch_until_it_is_shown(
    browser: Browser, edit_viewer: _EditViewer
) -> None:
    session = _open_edit_page(browser, edit_viewer, editing=None)
    card = _edit_card(session)
    try:
        session.page.wait_for_timeout(300)
        assert card.count() == 1 and card.locator("p, form, li").count() == 0
        assert not any("/patches" in url for url in session.requests), session.requests
        show = card.get_by_role("button", name="Show", exact=True)
        assert show.get_attribute("aria-expanded") == "false"
        show.focus()
        session.page.keyboard.press("Enter")
        _wait_listed(session)
        hide = card.get_by_role("button", name="Hide", exact=True)
        assert _focused(hide) and hide.get_attribute("aria-expanded") == "true"
        session.page.keyboard.press("Enter")
        session.wait_for(lambda: card.locator("p, form, li").count() == 0, "the card closed")
        assert session.errors == [], session.errors
    finally:
        session.page.close()


def test_box_editing_that_was_turned_off_stays_off_and_asks_for_no_patch(
    browser: Browser, edit_viewer: _EditViewer
) -> None:
    session = _open_edit_page(browser, edit_viewer, editing=False)
    try:
        session.page.wait_for_timeout(300)
        assert _edit_card(session).count() == 0
        assert not any("/patches" in url for url in session.requests), session.requests
        assert session.errors == [], session.errors
    finally:
        session.page.close()


def test_edit_boxes_moves_adds_deletes_undoes_and_redoes_through_the_patch_file(
    browser: Browser, edit_viewer: _EditViewer
) -> None:
    """With the setting on: the scene's patches are listed (the stale one with its reason),
    one is opened from the keyboard, and each change is one entry the server appended to
    the file: a world-frame move of a world box, a resize and a turn of a body-frame box, a
    delete, an add, an undo and a redo. The 3D view draws the patched frames, the history
    list says what each entry did, and the served patched frame is apply_patch's result.
    The scene's own files are never written."""
    scene_files = _scene_files(edit_viewer)
    session = _open_edit_page(browser, edit_viewer, editing=True)
    page = session.page
    card = _edit_card(session)
    try:
        _wait_listed(session)
        assert card.get_by_role("button", name="Open old").is_disabled()
        assert "no longer applies" in card.inner_text()
        card.get_by_role("button", name="Open review-1").focus()
        page.keyboard.press("Enter")
        session.wait_for(lambda: "0 entries in the log" in card.inner_text(), "the open patch")
        box_list = card.get_by_label("Box at this sample")
        session.wait_for(lambda: _focused(box_list), "focus on the box list, not the page")
        undo = card.get_by_role("button", name="Undo")
        redo = card.get_by_role("button", name="Redo")
        # Focusable while it cannot act, so focus is never dropped: marked, not disabled.
        assert undo.get_attribute("aria-disabled") == "true"
        assert "Nothing to undo." in card.inner_text()

        # Car 7, stored in the world frame: x from 6 to 6.5 m.
        _choose_box(session, "car 7 ")
        cx = _field(session, "Selected box", "cx")
        session.wait_for(lambda: cx.input_value() == "6.000", "car 7's fields")
        cx.fill("6.5")
        cx.press("Enter")
        _wait_entries(session, edit_viewer, 1)
        scene = read_scene(edit_viewer.scenes / SCENE_EDIT, points=False)
        car_7, car_8, cone = scene.annotations[:3]
        assert edit_viewer.log()[0] == {
            "id": "e1",
            "entry": "edit",
            "op": "set_center",
            "agent_id": "vehicle",
            "time_us": 0,
            "box": {"row": row_digest(car_7)},
            "frame": "world",
            "center": [6.5, -1.8, 0.75],
        }
        session.wait_for(lambda: cx.input_value() == "6.500", "the box drawn as patched")
        assert any(
            f"/api/scenes/{SCENE_EDIT}/patches/review-1/frame?time_us=0" in url
            for url in session.requests
        )

        # Car 8, stored in the body frame: 5 m long and turned to yaw 90 degrees.
        _choose_box(session, "car 8 ")
        cy = _field(session, "Selected box", "cy")
        shown = ("6.000", "3.000")
        session.wait_for(lambda: (cx.input_value(), cy.input_value()) == shown, "car 8's fields")
        _field(session, "Selected box", "length").fill("5")
        _field(session, "Selected box", "yaw").fill("90")
        _press(session, "Apply changes")
        _wait_entries(session, edit_viewer, 3)
        size, turn = edit_viewer.log()[1:3]
        assert size["op"] == "set_size" and size["size_lwh"] == [5, 1.8, 1.5]
        assert turn["op"] == "set_rotation" and turn["frame"] == "world"
        assert turn["box"] == {"row": row_digest(car_8)}
        rotation = cast(list[float], turn["rotation"])
        assert rotation == pytest.approx([0.5**0.5, 0.0, 0.0, 0.5**0.5], abs=1e-12)

        # The cone has no track id: its row digest names it.
        _choose_box(session, "cone (no track id)")
        _press(session, "Delete box")
        _wait_entries(session, edit_viewer, 4)
        assert edit_viewer.log()[3]["box"] == {"row": row_digest(cone)}
        session.wait_for(lambda: _chosen_box(session) == "Choose a box", "the selection cleared")
        assert _focused(box_list), "focus moved to the box list when the deleted box's form went"
        # The timeline's box counts are read again from the patched frames: 2 boxes at 0 µs now,
        # 1 at 100000 µs (before the patch: 3 and 1).
        bars = page.locator(".timeline-chart .hist > i")
        heights = "items => items.map(item => item.style.height)"
        session.wait_for(
            lambda: bars.evaluate_all(heights) == ["100%", "50%"],
            "the box counts of every sample read from the patched frames",
        )

        # A new box at the vehicle, with a note.
        _press(session, "Add a box…")
        new = "New box"
        session.wait_for(lambda: _field(session, new, "cx").input_value() == "2.000", "the form")
        _field(session, new, "category").fill("barrier")
        for name, value in (("cx", "3"), ("length", "2"), ("width", "0.5"), ("height", "1")):
            _field(session, new, name).fill(value)
        card.get_by_label("Note for the next change (optional)").fill("placed by hand")
        _press(session, "Add box")
        _wait_entries(session, edit_viewer, 5)
        added = edit_viewer.log()[4]
        keys_shown = ("op", "frame", "track_id", "category", "center", "size_lwh", "note")
        assert {key: added[key] for key in keys_shown} == {
            "op": "add",
            "frame": "world",
            "track_id": None,
            "category": "barrier",
            "center": [3, 0, 0],
            "size_lwh": [2, 0.5, 1],
            "note": "placed by hand",
        }
        session.wait_for(lambda: "added by e5" in _chosen_box(session), "the new box selected")
        assert _focused(box_list), "focus moved to the box list when the new-box form went"

        # Undo, then redo, from the keyboard only: focus stays where the key was pressed.
        undo.focus()
        page.keyboard.press("Enter")
        _wait_entries(session, edit_viewer, 6)
        assert _focused(undo), "focus stayed on Undo during and after the request"
        assert "· undone" in _history(session)[4]
        session.wait_for(
            lambda: not any("added by e5" in text for text in _box_options(session)),
            "the undone box gone from the sample",
        )
        assert "Redo edit e5: added a box of class barrier" in card.inner_text()
        session.wait_for(lambda: redo.get_attribute("aria-disabled") == "false", "redo ready")
        page.keyboard.press("Tab")
        assert _focused(redo)
        page.keyboard.press("Enter")
        _wait_entries(session, edit_viewer, 7)
        assert _focused(redo), "focus stayed on Redo"

        ids = [entry["id"] for entry in edit_viewer.log()]
        assert ids == ["e1", "e2", "e3", "e4", "e5", "u6", "r7"]
        lines = _history(session)
        assert lines[0].startswith("Edit e1: moved the box of row ")
        assert "to (6.500, -1.800, 0.750) m" in lines[0] and "· applied" in lines[0]
        assert lines[2].startswith("Edit e3: turned the box of row ")
        assert "to yaw 90.00°" in lines[2]
        assert lines[4].startswith("Edit e5: added a box of class barrier")
        assert "“placed by hand”" in lines[4]
        assert lines[5] == "Undo u6 of e5" and lines[6] == "Redo r7 of e5"
        assert "· applied" in lines[4]

        # The served patched frame is apply_patch's result, and the patch did what was asked.
        patched, keys = apply_patch_with_keys(scene, load_patch(read_document(edit_viewer.patch)))
        with urllib.request.urlopen(
            f"{edit_viewer.url}/api/scenes/{SCENE_EDIT}/patches/review-1/frame?time_us=0"
        ) as answer:
            served = cast(dict[str, object], json.loads(answer.read()))
        block = cast(dict[str, object], served.pop("patch"))
        assert served == frame_document(patched.scene, 0, keys=keys)
        assert (block["edited"], block["added"], block["deleted"]) == (2, 1, 1)
        at_zero = [box for box in patched.scene.annotations if box.time_us == 0]
        boxes = {(box.track_id, box.category): box for box in at_zero}
        assert set(boxes) == {("7", "car"), ("8", "car"), (None, "barrier")}
        assert boxes[("7", "car")].center == (6.5, -1.8, 0.75)
        assert boxes[("8", "car")].frame is BoxFrame.BODY
        assert boxes[("8", "car")].size_lwh == (5.0, 1.8, 1.5)

        # Nothing but the patch was written, and no writer's file was left.
        kept = {path.name for path in edit_viewer.patch.parent.iterdir()}
        assert kept == {"review-1.json", "old.json"}
        assert _scene_files(edit_viewer) == scene_files
        for theme in ("light", "dark"):
            page.emulate_media(color_scheme=theme)
            page.wait_for_function(f"document.documentElement.dataset.theme === '{theme}'")
            serious = _serious_axe(page, "section[aria-label='Edit boxes']")
            assert serious == [], (theme, serious)
        assert session.errors == [], session.errors
    finally:
        page.close()


def test_a_change_to_a_patch_that_changed_meanwhile_is_refused_and_the_history_read_again(
    browser: Browser, edit_viewer: _EditViewer
) -> None:
    """Another writer appends to the patch after the page read it. The page's next change
    carries the old log length: the server answers 409 and writes nothing, and the panel
    says so, reads the history again and shows the other writer's entry. The same change
    made again is written."""
    session = _open_edit_page(browser, edit_viewer, editing=True)
    page = session.page
    card = _edit_card(session)
    try:
        _wait_listed(session)
        card.get_by_role("button", name="Open review-1").click()
        session.wait_for(lambda: "0 entries in the log" in card.inner_text(), "the open patch")
        _choose_box(session, "car 7 ")

        scene = read_scene(edit_viewer.scenes / SCENE_EDIT, points=False)
        other = {
            "entry": "edit",
            "op": "set_class",
            "agent_id": "vehicle",
            "time_us": 0,
            "box": {"track_id": "7"},
            "category": "van",
        }
        append_entry(edit_viewer.scenes, scene, "review-1", other, expected_entries=0)

        _field(session, "Selected box", "category").fill("truck")
        card.get_by_role("button", name="Apply changes").click()
        status = card.locator("[role=status]")
        session.wait_for(lambda: "changed after it was read" in status.inner_text(), "the refusal")
        assert "Nothing was written" in status.inner_text()
        assert "The viewer read the patch again" in status.inner_text()
        assert [entry["id"] for entry in edit_viewer.log()] == ["e1"]
        theirs = "Edit e1: changed the class of the box with track id 7 to van"
        session.wait_for(
            lambda: _history(session)[:1] == [f"{theirs} · Vehicle 1 at 0 µs · applied"],
            "the other writer's entry in the history",
        )
        session.wait_for(
            lambda: _field(session, "Selected box", "category").input_value() == "van",
            "the box drawn with the other writer's class",
        )

        _field(session, "Selected box", "category").fill("truck")
        card.get_by_role("button", name="Apply changes").click()
        _wait_entries(session, edit_viewer, 2)
        assert edit_viewer.log()[1]["category"] == "truck"
        assert "Applied 1 change." in card.locator("[role=status]").inner_text()
        assert session.errors == [], session.errors
    finally:
        page.close()


# -- feature maps (model run --capture-features) ------------------------------------------------

_FEATURE_GRID: dict[str, object] = {
    "frame": "body",
    "agent_id": "vehicle",
    "world_from_body": {"qw": 1.0, "qx": 0.0, "qy": 0.0, "qz": 0.0}
    | {"tx": 0.0, "ty": 0.0, "tz": 0.0},
    "corner_xy_m": [-8.0, 3.0],
    "col_edge_xy_m": [16.0, 0.0],
    "row_edge_xy_m": [0.0, -6.0],
    "z_range_m": [-3.0, 1.0],
}


def _store_features(
    predictions: Path,
    run_id: str,
    times: list[int],
    agents: list[str],
    weights: dict[str, Any] | None = None,
) -> None:
    """Two frames of feature maps for the evaluated run, as the capture store stores them,
    then the byte budget: ``run.json`` says the scene's capture is partial and why."""
    writer: Any = load("opencood_features")  # the OpenCOOD plugin's own writer
    run_dir = predictions / run_id
    work = predictions.parent / "work"
    store = FeatureStore(run_dir, work, "m", requested=True, max_bytes=1 << 20, stored=None)
    store.begin_scene(SCENE_FULL)
    source = work.resolve() / "artifacts" / "m" / "features" / SCENE_FULL
    source.mkdir(parents=True)
    plane = np.array([[1.0, 2.0, 3.0], [4.0, 5.0, 6.0]])
    model: dict[str, Any] = {"class": "Fixture", "agent_layer": "backbone"}
    model["fused_layer"] = "fusion_net"
    shares: Any = None
    if weights is not None:  # equal shares, which add up to 1 in every cell
        model["weights"] = weights
        shares = np.full((len(agents), 2, 3), 1.0 / len(agents))
    for time_us in times:
        index, planes = writer.frame_documents(
            scene_id=SCENE_FULL,
            time_us=time_us,
            agent_ids=agents,
            agent_planes=np.array([plane * (i + 1) for i in range(len(agents))]),
            fused_plane=plane + 1.0,
            grid={**_FEATURE_GRID, "agent_id": agents[0]},
            model=model,
            shares=shares,
        )
        (source / f"{time_us}.features.json").write_bytes(index)
        (source / f"{time_us}.features.bin").write_bytes(planes)
        store.accept(time_us, [f"{time_us}.features.bin", f"{time_us}.features.json"])
    store.child_state(
        {"features": {"state": "budget", "reason": "a frame of 999 bytes did not fit"}},
        configured=False,
    )
    store.finish_scene()
    run_json = run_dir / "run.json"
    meta = json.loads(run_json.read_text(encoding="utf-8"))
    meta["provenance"] = {**(meta.get("provenance") or {}), "feature_capture": store.provenance()}
    run_json.write_text(json.dumps(meta), encoding="utf-8")


def _write_feature_roots(
    base: Path, weights: dict[str, Any] | None = None
) -> tuple[Path, Path, Path]:
    """The usual roots, with feature maps for the first two samples of the full scene's run."""
    scenes, maps, predictions = _write_roots(base)
    full = _full_scene()
    (run_id,) = [child.name for child in predictions.iterdir() if (child / "run.json").is_file()]
    times = list(pose_times(full))[:2]
    agents = [agent.agent_id for agent in full.agents[:2]]
    _store_features(predictions, run_id, times, agents, weights)
    return scenes, maps, predictions


@pytest.fixture
def feature_viewer_url(tmp_path: Path) -> Iterator[str]:
    yield from _serve_features(*_write_feature_roots(tmp_path))


def _serve_features(scenes: Path, maps: Path, predictions: Path) -> Iterator[str]:
    bundle = _bundle_dir()
    if bundle is None:
        _unavailable("no web bundle: set COPERCEIVE_WEB_DIST to a vite build directory")
    app = create_app(root=scenes, token=None, maps=maps, predictions=predictions, static=bundle)
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, name="viewer-features-e2e", daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started, "uvicorn did not start"
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)


def _feature_quads(session: _Session) -> list[list[float]]:
    """The positions of each feature quad on the stage, when the layer is shown."""
    return cast(
        list[list[float]],
        session.page.evaluate(
            """() => {
              const group = window.__COPERCEIVE_STAGE__.features;
              if (!group.visible) return [];
              const at = (mesh) => Array.from(mesh.geometry.getAttribute('position').array);
              return group.children.map(at);
            }"""
        ),
    )


def test_feature_maps_follow_the_timeline_and_say_where_and_why_they_stop(
    browser: Browser, feature_viewer_url: str
) -> None:
    """The panel is there for every scene and asks the server nothing until it is turned on.
    Then it draws the run's map of the sample on screen on the grid's rectangle, the timeline
    bands the samples that have one and marks where they stop, and the note says why (the byte
    budget) and what to do."""
    page = browser.new_page(viewport={"width": 1400, "height": 900})
    session = _Session(page, feature_viewer_url)
    try:
        session.open()
        switch = page.get_by_role("switch", name="Show feature maps")
        assert switch.get_attribute("aria-checked") == "false"
        assert not [url for url in session.requests if "/features" in url]
        switch.focus()
        page.keyboard.press("Enter")
        note = page.locator(".feature-maps [role=status]")
        session.wait_for(lambda: "Maps for 2 of" in note.inner_text(), "the feature note")
        assert "Feature maps stop after sample 2: the run's byte budget (--capture-max-bytes, " in (
            note.inner_text()
        )
        assert "run this scene again with a larger --capture-max-bytes and --force" in (
            note.inner_text()
        )
        session.wait_for(lambda: len(_feature_quads(session)) == 1, "the first sample's map")
        corners = [[-8, 3, -3], [8, 3, -3], [-8, -3, -3], [8, -3, -3]]
        assert _feature_quads(session) == [[value for corner in corners for value in corner]]
        bands = page.locator(".marker-feature")
        assert bands.count() == 1 and bands.get_attribute("title") == (
            "Feature maps from sample 1 to 2"
        )
        stop = page.locator(".marker-feature-stop")
        assert (stop.get_attribute("title") or "").startswith(
            "Feature maps stop after sample 2: the run's byte budget"
        )
        legend = page.locator(".feature-maps").inner_text()
        assert "Mean absolute activation of the fused features, 0 to " in legend
        assert "low" in legend and "high" in legend
        # Each agent's map before fusion can be chosen, by its display name.
        choice = page.locator(".feature-choice select")
        assert choice.locator("option").count() == 3
        assert "(before fusion)" in choice.locator("option").nth(1).inner_text()
        # Past the stop: no map, and the note says why.
        page.evaluate("() => document.activeElement && document.activeElement.blur()")
        page.keyboard.press("ArrowRight")
        page.keyboard.press("ArrowRight")
        session.wait_for(lambda: "No map at this sample." in note.inner_text(), "the stop note")
        session.wait_for(lambda: _feature_quads(session) == [], "the map to go")
        assert session.errors == [], session.errors
    finally:
        page.close()


def test_maps_that_are_not_on_this_computer_are_told_apart_and_shown_once_they_are(
    browser: Browser, feature_viewer_url: str, tmp_path: Path
) -> None:
    """The app's copy of a cluster run lacks the features folders: the block says how many
    samples the run saved maps for and that they are not here, and in a browser how to copy
    them. With the folder in place, turning the maps on again draws them."""
    (folder,) = [path for path in tmp_path.rglob("features") if (path / "index.json").is_file()]
    away = tmp_path / "away"
    folder.rename(away)
    page = browser.new_page(viewport={"width": 1400, "height": 900})
    session = _Session(page, feature_viewer_url)
    try:
        session.open()
        switch = page.get_by_role("switch", name="Show feature maps")
        switch.click()
        block = page.locator(".feature-maps")
        by_hand = "copy the scene's features folder into this copy of the run"
        session.wait_for(lambda: by_hand in block.inner_text(), "how to copy them")
        said = block.inner_text()
        assert "The run saved maps for 2 samples of this scene (0.1 MiB), but they are not" in said
        assert block.get_by_role("button", name="Fetch feature maps").count() == 0
        # The heading does not count "0 stored" above the number the run saved.
        heading = page.locator("summary", has_text="Feature maps")
        assert heading.text_content() == "Feature maps"
        assert _feature_quads(session) == []
        away.rename(folder)
        switch.click()
        switch.click()
        session.wait_for(lambda: len(_feature_quads(session)) == 1, "the first sample's map")
        assert by_hand not in block.inner_text()
        assert heading.text_content() == "Feature maps2 stored"
        assert session.errors == [], session.errors
    finally:
        page.close()


def test_a_clicked_prediction_and_the_feature_map_leave_each_other_alone(
    browser: Browser, feature_viewer_url: str
) -> None:
    """With a map drawn, a click on a drawn prediction opens its card and the map stays. The
    card stays when another map is chosen and when the maps are turned off."""
    page = browser.new_page(viewport={"width": 1400, "height": 900}, reduced_motion="reduce")
    session = _Session(page, feature_viewer_url)
    try:
        session.open()
        switch = page.get_by_role("switch", name="Show feature maps")
        switch.click()
        session.wait_for(lambda: len(_feature_quads(session)) == 1, "the first sample's map")
        # The run's false positive, alone at (50, 50), brought to the middle of the 3D view.
        box = (50.0, 50.0, 0.0)
        page.evaluate(
            """([x, y, z]) => {
              const stage = window.__COPERCEIVE_STAGE__;
              const away = stage.camera.position.clone().sub(stage.controls.target);
              stage.controls.target.set(x, y, z);
              stage.camera.position.copy(stage.controls.target).add(away);
              stage.requestRender();
            }""",
            list(box),
        )
        _click_world(session, box)
        card = page.locator("dd.eval-status-fp")
        session.wait_for(lambda: card.count() == 1, "the card of the prediction")
        assert len(_feature_quads(session)) == 1

        legend = page.locator(".feature-maps")
        page.locator(".feature-choice select").select_option(index=1)
        before = "this agent's features before fusion"
        session.wait_for(lambda: before in legend.inner_text(), "the legend of the agent's map")
        session.wait_for(lambda: len(_feature_quads(session)) == 1, "the agent's map")
        assert card.count() == 1
        switch.click()
        session.wait_for(lambda: _feature_quads(session) == [], "the maps turned off")
        assert card.count() == 1
        assert session.errors == [], session.errors
    finally:
        page.close()


@pytest.fixture
def weights_viewer_url(tmp_path: Path) -> Iterator[str]:
    """As :func:`feature_viewer_url`, with the agents' shares in the fusion stored as well."""
    said = {"measure": "fused_share", "layer": "backbone.fuse_modules.0.att", "reason": None}
    yield from _serve_features(*_write_feature_roots(tmp_path, weights=said))


def test_an_agents_share_in_the_fusion_can_be_chosen_and_says_what_it_is(
    browser: Browser, weights_viewer_url: str
) -> None:
    """The Map list offers each agent's share after the maps before fusion. Once chosen, the
    plane drawn is that agent's, and the legend says what the share is of, its range from 0
    to 1, and that it is no proof that the agent helped, with a link to the guide."""
    page = browser.new_page(viewport={"width": 1400, "height": 900})
    session = _Session(page, weights_viewer_url)
    drawn = "() => window.__COPERCEIVE_STAGE__.features.children.map((mesh) => mesh.userData.plane)"
    try:
        session.open()
        page.get_by_role("switch", name="Show feature maps").click()
        session.wait_for(lambda: page.evaluate(drawn) == ["fused"], "the fused map")
        choice = page.locator(".feature-choice select")
        values = [option.get_attribute("value") for option in choice.locator("option").all()]
        assert [str(value).split(":")[0] for value in values] == ["fused"] + ["agent"] * 2 + [
            "weight"
        ] * 2
        assert "(share in the fusion)" in choice.locator("option").nth(4).inner_text()
        block = page.locator(".feature-maps")
        assert "low" in block.inner_text() and "proof" not in block.inner_text()
        choice.select_option(index=4)
        session.wait_for(lambda: page.evaluate(drawn) == [values[4]], "the second agent's share")
        session.wait_for(lambda: "proof" in block.inner_text(), "the legend of the share")
        text = block.inner_text()
        assert "Share of the fused value that comes from this agent: 0 to 1 for every agent" in text
        assert "It describes one step inside the model. It is not a proof that the agent" in text
        assert "low" not in text.split("\n")
        link = block.get_by_role("link", name="measure what an agent adds")
        assert str(link.get_attribute("href")).endswith("/docs/guides/agent-contribution/")
        assert "Fusion weights not available" not in text
        assert session.errors == [], session.errors
    finally:
        page.close()


@dataclass(frozen=True)
class _LiveViewer:
    """A server with a live ROS 2 session that the test feeds itself (no ROS)."""

    url: str
    root: Path
    live: LiveSession

    def feed(self, *steps_ms: int) -> None:
        """One message of every topic per step; car2 sends no pose at 300 ms."""
        for at in steps_ms:
            rows = [pose1(at), live_sweep("car1", at), live_sweep("car2", at)]
            rows += [live_sweep("rsu1", at, 1), live_image(at)]
            if at != 300:
                rows.append(pose2(at))
            if "/car1/boxes" in self.live.topics:
                rows += [live_boxes(at), objects(at)]
            for topic, _, _, data in rows:
                self.live.deliver(topic, data, time.time_ns())


@pytest.fixture
def live_viewer(tmp_path: Path) -> Iterator[_LiveViewer]:
    yield from _serve_live(tmp_path, live_config())


@pytest.fixture
def live_boxes_viewer(tmp_path: Path) -> Iterator[_LiveViewer]:
    """The same, with a detector on car1 and ground truth from the roadside unit."""
    yield from _serve_live(tmp_path, live_config(detector=True, truth=True))


def _serve_live(tmp_path: Path, settings: BridgeConfig) -> Iterator[_LiveViewer]:
    bundle = _bundle_dir()
    if bundle is None:
        _unavailable("no web bundle: set COPERCEIVE_WEB_DIST to a vite build directory")
    live = live_session(settings, Limits(poses_per_topic=12, sweeps_per_topic=12))
    app = create_app(root=tmp_path / "library", token=None, static=bundle, live=live)
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, name="viewer-live-e2e", daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started, "uvicorn did not start"
    yield _LiveViewer(f"http://127.0.0.1:{port}", tmp_path / "library", live)
    server.should_exit = True
    thread.join(timeout=10)


def _open_live(page: Page, viewer: _LiveViewer) -> _Session:
    session = _Session(page, viewer.url)
    # Not "networkidle": the page of a live session keeps asking for new steps.
    page.goto(f"{viewer.url}/#/viewer", wait_until="load")
    session.wait_status("live:ros2 at")
    return session


def test_a_live_session_grows_the_timeline_and_is_recorded_with_the_keyboard(
    browser: Browser, live_viewer: _LiveViewer, shots: Path
) -> None:
    """The playhead follows the newest step until it is moved, an earlier step stays, a
    missing pose is named, and Record makes a scene that opens. Nothing asks the live routes
    once another scene is open."""
    page = browser.new_page(viewport={"width": 1400, "height": 900})
    live_viewer.feed(0, 100, 200)
    state = {"annotation_editing": True, "fault_studio": True}
    page.add_init_script(f"window.__COPERCEIVE_INITIAL_STATE__ = {json.dumps(state)};")
    session = _open_live(page, live_viewer)
    panel = page.get_by_role("region", name="Live session")
    studio = page.get_by_role("switch", name="Show fault studio")

    def blocks() -> list[int]:
        """The blocks whose settings are on and that need a scene on disk."""
        return [_edit_card(session).count(), studio.count()]

    def at(now: int, last: int) -> Callable[[], bool]:
        names = ("aria-valuenow", "aria-valuemax")
        return lambda: [session.slider(name) for name in names] == [now, last]

    def points() -> int:
        return int(page.evaluate("window.__LAST_DRAW__?.pointCount ?? -1"))

    try:
        session.wait_for(at(2, 2), "the three steps")
        assert page.locator("#scene-id").inner_text() == "Live ROS 2 session"
        assert "Live: showing the newest step." in panel.inner_text()
        assert blocks() == [0, 0]
        live_viewer.feed(300, 400)
        session.wait_for(at(4, 4), "the playhead to follow the two new steps")
        session.wait_for(lambda: points() == 5, "the points of all three agents")

        page.locator("canvas.viewer-canvas").focus()
        page.keyboard.press("ArrowLeft")
        session.wait_for(at(3, 4), "the step without a pose of car2")
        note = "Vehicle 2 has no pose at this step, so its sweep (lidar) is not drawn."
        session.wait_for(lambda: note in panel.inner_text(), "the missing pose to be named")
        session.wait_for(lambda: points() == 3, "the points of the two agents with a pose")
        live_viewer.feed(500)
        session.wait_for(at(3, 5), "the timeline to grow under a playhead that stays")
        page.screenshot(path=str(shots / "live-session.png"))
        panel.get_by_role("button", name="Go to the newest step").press("Enter")
        session.wait_for(at(5, 5), "the newest step")

        panel.get_by_label("Name of the new scene").fill("run-1")
        panel.get_by_role("button", name="Record", exact=True).press("Enter")
        session.wait_for(lambda: "Recording run-1" in panel.inner_text(), "the recording")
        live_viewer.feed(600, 700)
        panel.get_by_role("button", name="Stop and save").press("Enter")
        session.wait_for(lambda: "Saved as run-1." in panel.inner_text(), "the saved scene")
        assert (live_viewer.root / "run-1" / "COMPLETE.json").is_file()
        panel.get_by_role("button", name="Open run-1").press("Enter")
        session.wait_status("run-1 at")
        session.wait_for(at(0, 1), "the two recorded steps")
        assert panel.count() == 0
        page.wait_for_timeout(500)  # the last live answer may still be under way
        session.requests.clear()
        page.wait_for_timeout(1000)
        assert not [url for url in session.requests if url.startswith("/api/live")]

        # A block left on needs a scene on disk: nothing is asked of it for the live steps.
        assert blocks() == [1, 1]
        studio.click()
        detections = page.get_by_role("group", name="Detections of these faults")
        session.wait_for(lambda: detections.count() == 1, "the fault studio's job block")
        _turn_disagreement_on(session)
        session.wait_for(
            lambda: any("/run-1/disagreement" in url for url in session.requests), "its answer"
        )
        page.locator("#scene-id").click()
        page.locator("[role=option]", has_text="Live ROS 2 session").click()
        session.wait_status("live:ros2 at")
        page.wait_for_timeout(500)
        assert blocks() == [0, 0]
        assert detections.count() == 0
        needs_disk = ("/disagreement", "/fault-preview", "/patches")
        asked = [url for url in session.requests if any(part in url for part in needs_disk)]
        assert [url for url in asked if "/run-1/" not in url] == []
        assert session.errors == [], session.errors
    finally:
        page.close()


def _split_picture(page: Page) -> tuple[float, float] | None:
    """Width over height of the split view's place for a camera image, and of what is drawn in
    it on the dark ground; None while nothing is drawn."""
    shot = page.locator(".camera-split canvas").screenshot(
        style=".compass, .hud { visibility: hidden; }"
    )
    with Image.open(io.BytesIO(shot)) as pane:
        lit = pane.convert("L").point([0] * 32 + [255] * 224).getbbox()
        if lit is None:
            return None
        return pane.width / pane.height, (lit[2] - lit[0]) / (lit[3] - lit[1])


def test_live_detections_are_drawn_as_predictions_and_open_with_their_recording(
    browser: Browser, live_boxes_viewer: _LiveViewer, shots: Path
) -> None:
    """The boxes of a step in the controls, the legend and the card of a scene's predictions,
    ground truth apart from them, what came per topic, a box that is too late, and a recording
    that opens with its run and with the pictures of its camera without calibration. Reduced
    motion, so that the change to bird's-eye snaps and the camera is still for the click."""
    page = browser.new_page(viewport={"width": 1400, "height": 900}, reduced_motion="reduce")
    live_boxes_viewer.feed(0, 100, 200)
    page.add_init_script('window.__COPERCEIVE_INITIAL_STATE__ = {"fault_studio": true};')
    session = _open_live(page, live_boxes_viewer)
    panel = page.get_by_role("region", name="Live session")
    studio = page.get_by_role("switch", name="Show fault studio")
    status = page.get_by_role("list", name="Status legend")

    def drawn() -> str:
        return status.inner_text().replace("\n", " ")

    try:
        session.wait_for(lambda: session.slider("aria-valuemax") == 2, "the three steps")
        session.wait_for(lambda: drawn() == "Prediction, not evaluated 2", "the detector's boxes")
        said = "Vehicle 1, detector single (/car1/boxes): 3 messages with 6 boxes. "
        session.wait_for(lambda: f"{said}6 boxes on the timeline." in panel.inner_text(), "counts")
        truth = "RSU 1, ground truth (/rsu1/objects): 3 messages with 6 boxes. 6 boxes on"
        assert truth in panel.inner_text()
        assert "/car1/image: its images are recorded, and not shown" in panel.inner_text()
        # A detector's boxes are no run on a scene on disk, which a job for faults would need.
        assert studio.count() == 0
        source = page.get_by_role("group", name="Sources").get_by_role("button", name="single")
        source.focus()
        page.keyboard.press("Enter")
        session.wait_for(lambda: drawn() == "Prediction, not evaluated 0", "the source hidden")
        page.keyboard.press("Enter")
        session.wait_for(lambda: drawn() == "Prediction, not evaluated 2", "the source shown")
        page.locator("canvas.viewer-canvas").focus()
        # The car stands at (2, 2) and looks along y: its box at (9, 1, 0.5) is here. Clicked
        # from above: in Orbit a ground truth box of the roadside unit stands in front of it.
        box = (1.0, 11.0, 0.5)
        _, in_orbit = _on_screen(session, box)
        page.keyboard.press("2")
        session.wait_for(lambda: abs(_on_screen(session, box)[1] - in_orbit) > 20, "bird's-eye")
        _click_world(session, box)
        card = page.locator(".eval-status-unscored")
        session.wait_for(lambda: card.count() == 1, "the card of the prediction")
        assert card.inner_text() == "not evaluated"
        page.screenshot(path=str(shots / "live-detections.png"))

        live_boxes_viewer.live.deliver("/car1/boxes", live_boxes(100)[3], time.time_ns())
        late = "2 too late"
        session.wait_for(lambda: late in panel.inner_text(), "the late boxes to be counted")
        assert "A recording keeps them." in panel.inner_text()

        panel.get_by_label("Name of the new scene").fill("run-1")
        panel.get_by_label("Predictions run for the detections").fill("mine")
        panel.get_by_role("button", name="Record", exact=True).press("Enter")
        session.wait_for(lambda: "Recording run-1" in panel.inner_text(), "the recording")
        live_boxes_viewer.feed(300, 400)
        panel.get_by_role("button", name="Stop and save").press("Enter")
        saved = "Saved as run-1. The detections are its predictions run mine."
        session.wait_for(lambda: saved in panel.inner_text(), "the saved scene and run")
        panel.get_by_role("button", name="Open run-1").press("Enter")
        session.wait_status("run-1 at")
        chosen = page.locator("#prediction-run")
        session.wait_for(lambda: "mine (not evaluated)" in chosen.inner_text(), "its run chosen")
        session.wait_for(lambda: drawn() == "Prediction, not evaluated 2", "the recorded boxes")
        session.wait_for(lambda: studio.count() == 1, "the fault studio of the recorded scene")

        thumb = page.locator(".cam-thumb[data-camera='car1/front']")
        session.wait_for(lambda: thumb.locator("canvas").count() == 1, "the recorded picture")
        assert page.locator(".cam-thumb-image").count() == 0  # it has no frustum to show it on
        thumb.press("Enter")
        note = "This camera has no calibration in the scene"
        session.wait_for(lambda: page.get_by_text(note).count() == 1, "the picture alone")
        assert page.get_by_role("button", name="Lidar", exact=True).count() == 0
        session.wait_for(lambda: _split_picture(page) is not None, "the picture to be drawn")
        pane, picture = _split_picture(page) or (0.0, 0.0)
        assert abs(pane - 3 / 2) > 0.2  # its place has another shape than the 3 x 2 image
        assert picture == pytest.approx(3 / 2, rel=0.02)
        page.screenshot(path=str(shots / "camera-without-calibration.png"))
        assert session.errors == [], session.errors
    finally:
        page.close()


def test_a_live_page_that_falls_behind_says_so_and_stops_asking_at_the_end(
    browser: Browser, live_viewer: _LiveViewer
) -> None:
    page = browser.new_page(viewport={"width": 1400, "height": 900})
    live_viewer.feed(0, 100)
    session = _open_live(page, live_viewer)
    panel = page.get_by_role("region", name="Live session")
    try:
        session.wait_for(lambda: session.slider("aria-valuemax") == 1, "the first steps")
        assert "left the live" not in panel.inner_text()
        live_viewer.feed(*range(1000, 7000, 100))  # sixty steps at once; twelve sweeps are held
        session.wait_for(lambda: session.slider("aria-valuemax") == 61, "every one of the steps")
        gone = r"The points of \d+ sweeps left the live buffer before this page read them"
        session.wait_for(lambda: bool(re.search(gone, panel.inner_text())), "the notice")
        live_viewer.live.stopped("the ROS 2 client stopped: a test")
        ended = "The live session has ended (the ROS 2 client stopped: a test)."
        session.wait_for(lambda: ended in panel.inner_text(), "the end of the session")
        assert panel.get_by_role("button", name="Record", exact=True).is_disabled()
        page.wait_for_timeout(500)
        session.requests.clear()
        page.wait_for_timeout(1000)
        assert not [url for url in session.requests if url.startswith("/api/live")]
        assert session.errors == [], session.errors
    finally:
        page.close()


def test_a_live_page_reads_the_steps_on_while_the_points_are_slow(
    browser: Browser, live_viewer: _LiveViewer
) -> None:
    """The answers to the points requests are held back for more than three seconds while forty
    steps arrive, more than three times what the server's buffer keeps. The page asks for the
    steps all the same and loses none; they join in order once their points are read or gone."""
    page = browser.new_page(viewport={"width": 1400, "height": 900})
    live_viewer.feed(0, 100)
    session = _open_live(page, live_viewer)
    panel = page.get_by_role("region", name="Live session")
    slow = True
    held: list[Route] = []

    def hold(route: Route) -> None:
        if slow:
            held.append(route)
        else:
            route.continue_()

    def asked_after(step: int) -> Callable[[], bool]:
        return lambda: f"/api/live/steps?after={step}" in session.requests

    try:
        session.wait_for(lambda: session.slider("aria-valuemax") == 1, "the first steps")
        page.route(lambda url: "/api/live/points" in url, hold)
        for start in range(400, 4400, 400):
            live_viewer.feed(*range(start, start + 400, 100))
            session.wait_for(asked_after(2 + start // 100), "the page to ask for later steps")
            page.wait_for_timeout(300)
        assert len(held) == 4  # the other sweeps wait, and leave connections free
        # The four are of the steps from 400 to 700 ms: nothing after those has joined.
        assert session.slider("aria-valuemax") < 6
        reading = r"The points of \d+ steps are still being read"
        assert re.search(reading, panel.inner_text())

        slow = False
        for route in held:
            route.continue_()
        session.wait_for(lambda: session.slider("aria-valuemax") == 41, "all forty-two steps")
        assert session.slider("aria-valuenow") == 41
        newest = "window.__LAST_DRAW__?.pointCount ?? -1"
        session.wait_for(lambda: page.evaluate(newest) == 5, "the points of the newest step")
        text = panel.inner_text()
        assert re.search(r"The points of \d+ sweeps left the live buffer", text), text
        assert "left the live timeline" not in text
        assert "before the step was final" not in text
        page.locator("canvas.viewer-canvas").focus()
        for _ in range(35):
            page.keyboard.press("ArrowLeft")
        note = "The points of the sweep of Vehicle 1 (lidar) are gone"
        session.wait_for(lambda: note in panel.inner_text(), "an old step to say what is gone")
        assert session.errors == [], session.errors
    finally:
        page.close()


def test_a_save_refused_after_the_session_ended_goes_to_another_name(
    browser: Browser, live_viewer: _LiveViewer
) -> None:
    """The page no longer reads an ended session, and still learns that its recording waits
    for another name."""
    page = browser.new_page(viewport={"width": 1400, "height": 900})
    live_viewer.feed(0, 100)
    session = _open_live(page, live_viewer)
    panel = page.get_by_role("region", name="Live session")
    name = panel.get_by_label("Name of the new scene")
    try:
        name.fill("run-1")
        panel.get_by_role("button", name="Record", exact=True).press("Enter")
        session.wait_for(lambda: "Recording run-1" in panel.inner_text(), "the recording")
        live_viewer.feed(200, 300)
        live_viewer.live.stopped(None)
        ended = "The live session has ended. No step will follow."
        session.wait_for(lambda: ended in panel.inner_text(), "the end of the session")
        page.wait_for_timeout(500)
        (live_viewer.root / "run-1").mkdir()  # the name is taken meanwhile
        panel.get_by_role("button", name="Stop and save").press("Enter")
        session.wait_for(lambda: "run-1 is not saved yet." in panel.inner_text(), "the refusal")
        assert "already holds run-1" in panel.get_by_role("alert").inner_text()
        name.fill("run-2")
        panel.get_by_role("button", name="Save", exact=True).press("Enter")
        session.wait_for(lambda: "Saved as run-2." in panel.inner_text(), "the saved scene")
        assert (live_viewer.root / "run-2" / "COMPLETE.json").is_file()
        assert list((live_viewer.root / "run-1").iterdir()) == []
        assert session.errors == [], session.errors
    finally:
        page.close()


# --- Export labels (the raw dataset's own label files, from the Edit boxes card) --------
SCENE_LABELS = "own-scene"


@pytest.fixture
def labels_viewer(tmp_path: Path) -> Iterator[_EditViewer]:
    """A server over a scene prepared from a small synthetic dataset in ``raw`` beside it,
    whose label format holds no tilt. Patch review-1 moves one box and tilts another."""
    raw, scenes = tmp_path / "raw", tmp_path / "scenes"
    raw.mkdir()
    release = RELEASES["generic"](raw)
    ingest(GenericAdapter(), raw, scenes, params=release.params, workers=1)
    scene = read_scene(scenes / SCENE_LABELS, points=False)
    create_patch(scenes, scene, "review-1")
    moved, tilted = scene.annotations[:2]
    body = {"entry": "edit", "agent_id": moved.agent_id, "time_us": moved.time_us, "frame": "body"}
    edits: list[dict[str, object]] = [
        {**body, "op": "set_center", "box": {"row": row_digest(moved)}, "center": [9.0, 1.0, 0.8]},
        {
            **body,
            "op": "set_rotation",
            "box": {"row": row_digest(tilted)},
            "rotation": [0.9961946980917455, 0.08715574274765817, 0.0, 0.0],
        },
    ]
    for count, edit in enumerate(edits):
        append_entry(scenes, scene, "review-1", edit, expected_entries=count)
    yield from _serve_scenes(scenes, SCENE_LABELS)


def _files(folder: Path) -> dict[str, bytes]:
    files = (path for path in folder.rglob("*") if path.is_file())
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in files}


def _open_labels_dialog(session: _Session) -> Locator:
    """Open Export labels… from the keyboard, and wait until its fields are there."""
    opener = _edit_card(session).get_by_role("button", name="Export labels…")
    session.wait_for(lambda: opener.count() == 1, "the open patch")
    session.wait_for(lambda: opener.get_attribute("aria-disabled") != "true", "the button ready")
    opener.focus()
    session.page.keyboard.press("Enter")
    dialog = session.page.get_by_role("dialog", name="Export labels")
    session.wait_for(lambda: dialog.locator("input[name='raw']").count() == 1, "the fields")
    return dialog


def test_the_labels_are_checked_then_written_and_never_over_a_folder(
    browser: Browser, labels_viewer: _EditViewer, shots: Path
) -> None:
    """From the keyboard: the dialog asks nothing before it is opened, refuses empty and
    relative folders at their fields, checks without writing, offers what the format cannot
    hold only as a choice, writes the folder the command writes, and refuses it a second time
    in the exporter's words. Escape closes it and gives the focus back."""
    viewer = labels_viewer
    raw, scenes = viewer.scenes.parent / "raw", viewer.scenes
    out, before = viewer.scenes.parent / "labels", _files(raw)
    session = _open_edit_page(browser, viewer, editing=True)
    page = session.page

    def exports() -> int:
        return sum("label-export" in url for url in session.requests)

    try:
        _wait_listed(session)
        _press(session, "Open review-1")
        _wait_entries(session, viewer, 2)
        assert exports() == 0, session.requests
        dialog = _open_labels_dialog(session)
        said = dialog.inner_text
        assert "The format is generic." in said() and "computer" in said()
        dialog.locator("summary").press("Enter")
        session.wait_for(lambda: "a tilted box cannot be held" in said(), "what the format holds")

        dialog.get_by_role("button", name="Check").press("Enter")
        session.wait_for(lambda: "Give a folder that does not exist yet." in said(), "the problems")
        fields = {name: dialog.locator(f"input[name='{name}']") for name in ("raw", "out")}
        fields["raw"].fill(str(raw))
        fields["out"].fill("labels")
        fields["out"].press("Enter")
        session.wait_for(lambda: "Give the full path" in said(), "the relative folder refused")
        assert fields["out"].get_attribute("aria-invalid") == "true"
        assert exports() == 1  # opening it

        fields["out"].fill(str(out))
        fields["out"].press("Enter")
        title = dialog.locator("h3")
        cannot = "The format cannot hold 1 part of this patch"
        session.wait_for(lambda: title.all_inner_texts() == [cannot], "the check's result", 60)
        session.wait_for(lambda: _focused(title), "focus on the result")
        assert "Nothing is written yet." in said() and "1 changed, 0 added, 0 deleted." in said()
        assert "the box is tilted" in dialog.locator("ul[tabindex]").inner_text()
        # The labels read as written, and the choice is a tick box beside its sentence.
        labels = [text.strip() for text in dialog.locator("label").all_inner_texts()]
        assert "Raw dataset folder: the one the scene was prepared from" in labels, labels
        assert "Leave these out of the export, and list them in its manifest" in labels, labels
        tick = dialog.get_by_role("checkbox", name="Leave these out")
        row = "(box) => getComputedStyle(box.parentElement).flexDirection === 'row'"
        assert tick.evaluate(row) and tick.evaluate("(box) => box.offsetWidth < 30")
        write = dialog.get_by_role("button", name="Write the folder")
        assert write.get_attribute("aria-disabled") == "true"
        asked = exports()
        write.press("Enter")
        tick.press("Space")
        session.wait_for(lambda: write.get_attribute("aria-disabled") != "true", "the choice made")
        assert exports() == asked and not out.exists()
        assert _serious_axe(page, "dialog.label-export") == []
        page.screenshot(path=str(shots / "export-labels.png"))

        write.press("Enter")
        done = "The labels are written"
        session.wait_for(lambda: title.all_inner_texts() == [done], "the export's end", 60)
        session.wait_for(lambda: _focused(title), "focus on the result")
        assert str(out) in said() and "Left out:" in said()
        other = viewer.scenes.parent / "by-command"
        command = ["patches", "export", str(viewer.patch), "--scenes", str(scenes), "--leave-out"]
        main([*command, f"--raw={raw}", f"--out={other}"])
        written = _files(out)
        assert written == _files(other) and "agents/ego/boxes.csv" in written

        page.keyboard.press("Escape")
        session.wait_for(lambda: dialog.count() == 0, "the dialog closed")
        opener = _edit_card(session).get_by_role("button", name="Export labels…")
        session.wait_for(lambda: _focused(opener), "focus back on the button")
        _open_labels_dialog(session)
        assert title.all_inner_texts() == [done] and fields["out"].input_value() == str(out)
        dialog.get_by_role("button", name="Check").press("Enter")
        refused = "This export was refused"
        session.wait_for(lambda: title.all_inner_texts() == [refused], "the refusal", 60)
        assert f"{out} exists. Labels are exported only into a folder that does not" in said()
        assert _files(out) == written and _files(raw) == before
        assert session.errors == [], session.errors
    finally:
        page.close()


def test_a_running_check_is_shown_and_goes_on_when_the_dialog_is_closed(
    browser: Browser, labels_viewer: _EditViewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While it runs the dialog says so and its buttons cannot start another; the page works on,
    and a dialog opened again, also after a reload, shows the running check and then its end."""
    release = threading.Event()

    def held(*_args: object, **_options: object) -> LabelExport:
        assert release.wait(120)
        raise PatchError("the raw folder went away")

    monkeypatch.setattr("coperceive.app.label_export.check_labels", held)
    session = _open_edit_page(browser, labels_viewer, editing=True)
    page = session.page
    try:
        _wait_listed(session)
        _press(session, "Open review-1")
        dialog = _open_labels_dialog(session)
        dialog.locator("input[name='raw']").fill("/raw")
        dialog.locator("input[name='out']").fill("/labels")
        dialog.get_by_role("button", name="Check").press("Enter")
        title = dialog.locator("h3")
        session.wait_for(lambda: title.all_inner_texts() == ["Checking…"], "the running check")
        assert dialog.get_by_role("button", name="Check").get_attribute("aria-disabled") == "true"
        assert "In the desktop app, keep the viewer window open" in dialog.inner_text()
        dialog.get_by_role("button", name="Close").press("Enter")
        session.wait_for(lambda: dialog.count() == 0, "the dialog closed")
        _press(session, "Close patch")
        _wait_listed(session)

        page.reload(wait_until="networkidle")
        session.wait_status(f"{SCENE_LABELS} at 0 µs")
        _press(session, "Show")
        _wait_listed(session)
        _press(session, "Open review-1")
        _open_labels_dialog(session)
        session.wait_for(lambda: title.all_inner_texts() == ["Checking…"], "the check still there")
        assert dialog.locator("input[name='out']").input_value() == "/labels"
        release.set()
        refused = ["This export was refused"]
        session.wait_for(lambda: title.all_inner_texts() == refused, "the check's end", 60)
        assert "the raw folder went away" in dialog.inner_text()
        assert session.errors == [], session.errors
    finally:
        release.set()
        page.close()


def test_a_server_without_a_live_session_is_never_asked_for_one(session: _Session) -> None:
    session.choose_scene(SCENE_BARE)
    assert not [url for url in session.requests if "/api/live" in url]
    assert session.page.get_by_role("region", name="Live session").count() == 0


@pytest.fixture
def live_feature_viewer(tmp_path: Path) -> Iterator[_LiveViewer]:
    """A live session with a detector on car1, beside prepared scenes, one of them with a run
    that saved feature maps."""
    bundle = _bundle_dir()
    if bundle is None:
        _unavailable("no web bundle: set COPERCEIVE_WEB_DIST to a vite build directory")
    scenes, maps, predictions = _write_feature_roots(tmp_path)
    live = live_session(live_config(detector=True, truth=True))
    app = create_app(
        root=scenes, token=None, maps=maps, predictions=predictions, static=bundle, live=live
    )
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, name="viewer-live-features-e2e", daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started, "uvicorn did not start"
    yield _LiveViewer(f"http://127.0.0.1:{port}", scenes, live)
    server.should_exit = True
    thread.join(timeout=10)


def test_feature_maps_are_not_offered_for_a_live_session(
    browser: Browser, live_feature_viewer: _LiveViewer
) -> None:
    """The boxes of the session are drawn as predictions, but they come from a detector's
    messages and not from a run folder, so there are no maps and the block is absent. So it is
    after the maps of another scene were on: the map and the timeline's marks go with that
    scene, nothing is asked about feature maps while the session's timeline grows, and all of
    it is there again back on the scene."""
    page = browser.new_page(viewport={"width": 1400, "height": 900})
    live_feature_viewer.feed(0, 100, 200)
    session = _open_live(page, live_feature_viewer)
    switch = page.get_by_role("switch", name="Show feature maps")
    marks = page.locator(".marker-feature, .marker-feature-stop")
    status = page.get_by_role("list", name="Status legend")

    def predicted() -> bool:
        return status.inner_text().replace("\n", " ") == "Prediction, not evaluated 2"

    def newest(step: int) -> Callable[[], bool]:
        return lambda: session.slider("aria-valuemax") == step

    def asked() -> list[str]:
        return [url for url in session.requests if "/features" in url]

    try:
        session.wait_for(newest(2), "the first steps")
        session.wait_for(predicted, "the detector's boxes as predictions")
        assert switch.count() == 0

        session.choose_scene(SCENE_FULL)
        switch.click()
        session.wait_for(lambda: marks.count() == 2, "the band and the stop")
        session.wait_for(lambda: len(_feature_quads(session)) == 1, "the first sample's map")

        session.requests.clear()
        page.locator("#scene-id").click()
        page.locator("[role=option]", has_text="Live ROS 2 session").click()
        session.wait_status("live:ros2 at")
        session.wait_for(newest(2), "the live timeline")
        live_feature_viewer.feed(300, 400)
        session.wait_for(newest(4), "the two new steps")
        session.wait_for(predicted, "the detector's boxes of the newest step")
        page.wait_for_timeout(500)
        assert (switch.count(), marks.count(), _feature_quads(session)) == (0, 0, [])
        assert asked() == []

        session.choose_scene(SCENE_FULL)
        session.wait_for(lambda: marks.count() == 2, "the band and the stop again")
        session.wait_for(lambda: len(_feature_quads(session)) == 1, "the map again")
        assert switch.get_attribute("aria-checked") == "true"
        session.wait_for(lambda: len(asked()) > 0, "the maps to be asked for again")
        assert all(f"/{SCENE_FULL}/" in url for url in asked())
        assert session.errors == [], session.errors
    finally:
        page.close()


def _open_patch_at_box(session: _Session, starts: str, entries: int = 0) -> None:
    _wait_listed(session)
    card = _edit_card(session)
    card.get_by_role("button", name="Open review-1").click()
    said = f"{entries} entries in the log"
    session.wait_for(lambda: said in card.inner_text(), "the open patch")
    _choose_box(session, starts)


def _plan(session: _Session, starts: str) -> Locator:
    """The group that says what a copy or a fill would add, once it is on screen."""
    group = _edit_card(session).locator("[role=group].edit-plan")
    session.wait_for(
        lambda: group.count() == 1 and group.inner_text().startswith(starts), f"plan {starts!r}"
    )
    return group


def _go_to_sample(session: _Session, key: str, time_us: int) -> None:
    session.page.locator("[role=slider][aria-label=Sample]").focus()
    session.page.keyboard.press(key)
    session.wait_status(f"{SCENE_EDIT} at {time_us} µs")


def test_copy_and_fill_show_what_will_change_and_each_is_one_step_of_undo(
    browser: Browser, propagate_viewer: _EditViewer
) -> None:
    """A box is copied to the agents chosen and a track is filled between two keyframes,
    from the keyboard. Each first says how many boxes, for which agents and samples, and why
    a place gets none, with nothing written; the boxes are propagate_to_agent's and
    interpolate_track's; one Undo takes each back whole."""
    viewer = propagate_viewer
    scene_files = _scene_files(viewer)
    scene = read_scene(viewer.scenes / SCENE_EDIT, points=False)
    start, _middle, end = scene.annotations[:3]
    session = _open_edit_page(browser, viewer, editing=True)
    page = session.page
    card = _edit_card(session)
    copy = card.get_by_role("button", name="Copy to the other agents…")
    try:
        _open_patch_at_box(session, "car 7 · Vehicle 1")
        assert "Mark a track's box as a keyframe at two samples" in card.inner_text()
        copy.focus()
        page.keyboard.press("Enter")
        plan = _plan(session, "Copy car 7 of Vehicle 1 at 0 µs to the other agents")
        title = plan.locator("h5")
        session.wait_for(lambda: _focused(title), "focus on the plan")
        text = plan.inner_text()
        assert "Adds 2 boxes of class car with track id 7, in one step of undo." in text
        assert "1 place gets none, for the reason given. Nothing is written yet." in text
        assert "RSU 1: no box. agent mast at 0 us already has a box with track id '7'" in text
        assert viewer.log() == []
        drone = plan.get_by_role("checkbox", name="Drone 1: add a box")
        drone.focus()
        page.keyboard.press("Space")
        session.wait_for(lambda: "Adds 1 box of" in plan.inner_text(), "the drone left out")
        page.keyboard.press("Space")
        session.wait_for(lambda: "Adds 2 boxes of" in plan.inner_text(), "the drone back")
        for theme in ("light", "dark"):
            page.emulate_media(color_scheme=theme)
            page.wait_for_function(f"document.documentElement.dataset.theme === '{theme}'")
            serious = _serious_axe(page, "section[aria-label='Edit boxes']")
            assert serious == [], (theme, serious)
        plan.get_by_role("button", name="Add 2 boxes").focus()
        page.keyboard.press("Enter")
        session.wait_for(lambda: len(viewer.log()) == 2, "two entries in the file")
        assert [(entry["op"], entry["group"]) for entry in viewer.log()] == [("add", "e1")] * 2
        added = apply_patch(scene, load_patch(read_document(viewer.patch))).scene.annotations[4:]
        assert added == tuple(
            propagate_to_agent(scene, start, agent_id).body for agent_id in ("other", "uav")
        )
        line = "Edits e1 to e2, one step: added 2 boxes of class car with track id 7"
        where = " · Vehicle 2, Drone 1 at 0 µs · applied"
        session.wait_for(lambda: _history(session) == [line + where], "one line for the step")
        session.wait_for(lambda: _focused(copy), "focus back on the button that opened the plan")
        session.wait_for(lambda: len(_box_options(session)) == 5, "the copies drawn")

        _press(session, "Undo")
        session.wait_for(
            lambda: _history(session)[-1:] == ["Undo u3 of e1 to e2"], "one undo for both"
        )
        session.wait_for(lambda: len(_box_options(session)) == 3, "both copies gone")
        assert apply_patch(scene, load_patch(read_document(viewer.patch))).scene == scene

        # Keyframes at 0 and 400000 µs, then the samples between them.
        _press(session, "Mark as keyframe")
        session.wait_for(lambda: "This box is a keyframe." in card.inner_text(), "the first mark")
        _go_to_sample(session, "End", 400_000)
        _choose_box(session, "car 7 · Vehicle 1")
        _press(session, "Mark as keyframe")
        between = card.get_by_label("Between keyframes")
        session.wait_for(lambda: between.count() == 1, "the two keyframes offered")
        pair = "Track 7 · Vehicle 1 · 0 to 400000 µs (0.400 s apart)"
        assert between.locator("option").all_inner_texts() == [pair]
        _press(session, "Fill between keyframes…")
        plan = _plan(session, "Fill track 7 of Vehicle 1 from 0 to 400000 µs (0.400 s apart)")
        places = plan.locator("li").all_inner_texts()
        assert places[:2] == ["100000 µs: add a box", "200000 µs: add a box"]
        assert places[2].startswith("300000 µs: no box. agent ego at 300000 us already has a box")
        assert len(viewer.log()) == 5
        plan.get_by_role("button", name="Add 2 boxes").click()
        session.wait_for(lambda: len(viewer.log()) == 7, "the fill in the file")
        added = apply_patch(scene, load_patch(read_document(viewer.patch))).scene.annotations[4:]
        assert added == interpolate_track(scene, start, end)[:2]
        line = "Edits e6 to e7, one step: added 2 boxes of class car with track id 7"
        where = " · Vehicle 1 at 100000 to 200000 µs · applied"
        session.wait_for(lambda: _history(session)[-1] == line + where, "one line for the fill")
        _press(session, "Undo")
        session.wait_for(
            lambda: _history(session)[-1] == "Undo u8 of e6 to e7", "one undo for the fill"
        )
        assert apply_patch(scene, load_patch(read_document(viewer.patch))).scene == scene

        _press(session, "Remove keyframe mark")
        session.wait_for(lambda: len(viewer.log()) == 9, "the mark removed in the file")
        assert viewer.log()[-1]["op"] == "clear_keyframe"
        session.wait_for(lambda: between.count() == 0, "no pair of keyframes any more")
        assert _scene_files(viewer) == scene_files
        assert session.errors == [], session.errors
    finally:
        page.close()


def _show_queue(session: _Session, progress: str) -> Locator:
    """Open the patch and the review queue from the keyboard; the list of entries."""
    _wait_listed(session)
    card = _edit_card(session)
    card.get_by_role("button", name="Open review-1").press("Enter")
    show = card.get_by_role("button", name="Show the queue")
    session.wait_for(lambda: show.count() == 1, "the open patch")
    assert not any("/queue" in url for url in session.requests), "asked for before it is shown"
    show.press("Enter")
    session.wait_for(lambda: progress in card.inner_text(), f"queue with {progress!r}")
    return card.get_by_label("Entries, highest score first")


def test_the_review_queue_leads_from_an_entry_to_its_box_and_keeps_what_was_done(
    browser: Browser, queue_viewer: _EditViewer
) -> None:
    """From the keyboard: the entries in order, one opened, its box copied to the agent that
    lacks it and the entry resolved, the next one marked as reviewed with a note; after a
    reload both are still so, and Undo takes the mark back."""
    viewer = queue_viewer
    scene_files = _scene_files(viewer)
    session = _open_edit_page(browser, viewer, editing=True)
    page = session.page
    card = _edit_card(session)
    try:
        entries = _show_queue(session, "0 of 6 reviewed, 0 entries resolved by this patch.")
        lines = entries.locator("option").all_inner_texts()
        first = "1. 100000 µs · score 2 · Pose or size · Vehicle 1, Vehicle 2 · car 7 · open"
        assert lines[0] == first
        assert [line.split(" µs")[0] for line in lines] == [
            *("1. 100000", "2. 100000", "3. 200000", "4. 250000", "5. 300000", "6. 0")
        ]
        entries.focus()
        page.keyboard.press("k")  # before the first comes the last: car 8, which only a has
        opened = "Opened entry 6 of 6 at 0 µs. Its box of Vehicle 1 is selected below."
        session.wait_for(lambda: opened in card.inner_text(), "the last entry opened")
        session.wait_for(lambda: _chosen_box(session).startswith("car 8 · Vehicle 1"), "its box")
        assert _focused(entries) and "Vehicle 2 has no box for it here." in card.inner_text()

        card.get_by_role("button", name="Copy to the other agents…").press("Enter")
        plan = _plan(session, "Copy car 8 of Vehicle 1 at 0 µs to the other agents")
        assert "Adds 1 box of class car" in plan.inner_text()  # only the agent of the entry
        assert not plan.get_by_role("checkbox", name="Vehicle 3: add a box").is_checked()
        plan.get_by_role("button", name="Add 1 box").press("Enter")
        solved = "0 of 5 reviewed, 1 entry resolved by this patch."
        session.wait_for(lambda: solved in card.inner_text(), "the entry resolved")
        assert [(entry["op"], entry["agent_id"]) for entry in viewer.log()] == [("add", "b")]
        assert entries.locator("option:checked").inner_text().endswith("car 8 · resolved")

        entries.focus()
        page.keyboard.press("j")
        session.wait_status(f"{SCENE_EDIT} at 100000 µs")
        session.wait_for(lambda: _chosen_box(session).startswith("car 7 · Vehicle 1"), "car 7")
        assert _focused(entries)
        card.get_by_label("Note for the next change (optional)").fill("late pose of b")
        mark = card.get_by_role("button", name="Mark as reviewed", exact=True)
        session.wait_for(lambda: mark.get_attribute("aria-disabled") != "true", "mark ready")
        mark.press("Enter")
        both = "1 of 5 reviewed, 1 entry resolved by this patch."
        session.wait_for(lambda: both in card.inner_text(), "the mark")
        assert "Reviewed (m2). Note: “late pose of b”" in card.inner_text()
        entry = viewer.log()[1]
        assert (entry["entry"], entry["kind"]) == ("review", "geometry")
        assert entry["note"] == "late pose of b"
        assert _history(session)[1].startswith("Review m2: marked the geometry entry of ")
        assert card.locator("ol.edit-history").get_attribute("tabindex") == "0"
        for theme in ("light", "dark"):
            page.emulate_media(color_scheme=theme)
            page.wait_for_function(f"document.documentElement.dataset.theme === '{theme}'")
            serious = _serious_axe(page, "section[aria-label='Edit boxes']")
            assert serious == [], (theme, serious)

        session.requests.clear()
        page.reload(wait_until="networkidle")
        _press(session, "Show")
        entries = _show_queue(session, both)
        lines = entries.locator("option").all_inner_texts()
        assert lines[0].endswith("car 7 · reviewed") and lines[-1].endswith("car 8 · resolved")
        card.get_by_label("Unreviewed only").press("Space")
        session.wait_for(lambda: entries.locator("option").count() == 4, "the unreviewed only")
        # The first entry of the list was not opened or chosen yet, so it cannot be marked; nor
        # can the one that moves up when the marked one leaves the list.
        mark = card.get_by_role("button", name="Mark as reviewed", exact=True)
        assert mark.get_attribute("aria-disabled") == "true"
        assert "Open an entry, or choose it in the list, before you mark it." in card.inner_text()
        _press(session, "Next unreviewed")
        session.wait_for(lambda: mark.get_attribute("aria-disabled") != "true", "mark ready again")
        mark.press("Enter")
        session.wait_for(lambda: "2 of 5 reviewed" in card.inner_text(), "the second mark")
        session.wait_for(lambda: entries.locator("option").count() == 3, "the marked entry left")
        assert _focused(mark) and mark.get_attribute("aria-disabled") == "true"
        mark.press("Enter")
        page.wait_for_timeout(300)
        assert len(viewer.log()) == 3
        for left in ("1 of 5 reviewed", "0 of 5 reviewed"):
            _press(session, "Undo")
            session.wait_for(lambda text=left: text in card.inner_text(), "a mark undone")
        assert _scene_files(viewer) == scene_files
        assert session.errors == [], session.errors
    finally:
        page.close()


def test_a_queue_entry_that_cannot_be_opened_says_why(
    browser: Browser, queue_viewer: _EditViewer
) -> None:
    """A label time without any pose is no sample of the viewer, and the box of an entry that
    was resolved by deleting it is gone: each is said, and nothing is selected."""
    viewer = queue_viewer
    scene = read_scene(viewer.scenes / SCENE_EDIT, points=False)
    gone = {"agent_id": "a", "time_us": 0, "box": {"track_id": "8"}}
    delete = {"entry": "edit", "op": "delete", **gone}
    append_entry(viewer.scenes, scene, "review-1", delete, expected_entries=0)
    session = _open_edit_page(browser, viewer, editing=True)
    card = _edit_card(session)
    try:
        entries = _show_queue(session, "0 of 5 reviewed, 1 entry resolved by this patch.")
        entries.select_option(index=4)
        _press(session, "Open entry")
        why = "Entry 5 cannot be opened: no agent has a pose at 300000 µs"
        session.wait_for(lambda: why in card.inner_text(), "the reason")
        entries.select_option(index=5)
        _press(session, "Open entry")
        why = "Its box of Vehicle 1 is gone: an edit of this patch deleted it."
        session.wait_for(lambda: why in card.inner_text(), "the box that is gone")
        assert _chosen_box(session) == "Choose a box"
        assert session.errors == [], session.errors
    finally:
        session.page.close()


def test_an_entry_that_was_left_changes_nothing_later(
    browser: Browser, queue_viewer: _EditViewer
) -> None:
    """An entry whose sample was left before it was drawn selects nothing on a later visit, and
    the box of an opened entry, chosen again in the list, starts an ordinary copy."""
    session = _open_edit_page(browser, queue_viewer, editing=True)
    page = session.page
    card = _edit_card(session)
    held: list[Route] = []
    holding = True

    def hold(route: Route) -> None:
        if holding:
            held.append(route)
        else:
            route.continue_()

    try:
        page.route(lambda url: "/patches/review-1/frame?time_us=100000" in url, hold)
        entries = _show_queue(session, "0 of 6 reviewed")
        entries.select_option(index=0)
        _press(session, "Open entry")
        session.wait_for(lambda: session.slider("aria-valuenow") == 1, "the entry's sample")
        slider = page.locator("[role=slider][aria-label=Sample]")
        slider.press("ArrowRight")
        session.wait_for(lambda: session.slider("aria-valuenow") == 2, "the next sample")
        holding = False
        for route in held:
            route.continue_()
        slider.press("ArrowLeft")
        drawn = "car 9 · Vehicle 1"
        session.wait_for(
            lambda: any(text.startswith(drawn) for text in _box_options(session)), "it drawn"
        )
        page.wait_for_timeout(300)
        assert _chosen_box(session) == "Choose a box"
        assert "Opened entry 1" not in card.inner_text()

        entries.select_option(index=5)
        _press(session, "Open entry")
        session.wait_for(lambda: _chosen_box(session).startswith("car 8 · Vehicle 1"), "car 8")
        card.get_by_label("Box at this sample").select_option(index=0)
        _choose_box(session, "car 8 · Vehicle 1")
        _press(session, "Copy to the other agents…")
        plan = _plan(session, "Copy car 8 of Vehicle 1 at 0 µs to the other agents")
        assert "Adds 2 boxes of class car" in plan.inner_text()
        assert session.errors == [], session.errors
    finally:
        page.close()


SCENE_NEAR = "Near-000"
SCENE_SMALL = "Small-000"
SCENE_TORN = "Torn-000"


@pytest.fixture
def library_viewer(tmp_path: Path) -> Iterator[_EditViewer]:
    """The queue scene, one with fewer records and an empty review-1, one with fewer still and
    no patch, and a folder that is listed but holds no scene."""
    near = disagreement_scene(SCENE_NEAR)
    small = disagreement_scene(SCENE_SMALL)
    kept = tuple(box for box in small.annotations if box.time_us != 100_000)
    small = replace(small, annotations=kept, objects=shared_objects(kept))
    torn = tmp_path / "scenes" / SCENE_TORN
    torn.mkdir(parents=True)
    (torn / "manifest.json").write_text("{}", encoding="utf-8")
    (torn / "COMPLETE.json").write_text("{}\n", encoding="utf-8")
    create_patch(tmp_path / "scenes", near, "review-1")
    yield from _serve_edits(tmp_path, _queue_scene(), near, small)


def _command_lines(viewer: _EditViewer) -> list[str]:
    """The lines the list must show: what the command counts, in its order."""
    folders = [viewer.scenes / name for name in (SCENE_EDIT, SCENE_NEAR, SCENE_SMALL, SCENE_TORN)]
    made = library_queue(viewer.scenes, folders, DisagreementThresholds(), patch_id="review-1")
    lines: list[str] = []
    for at, row in enumerate(cast(list[dict[str, Any]], made["scenes"]), 1):
        queue = row["queue"]
        done = f"{queue['progress']['reviewed']} of {queue['progress']['entries']} reviewed"
        used = "as stored" if queue["patch_id"] is None else f"patch {queue['patch_id']}"
        lines.append(f"{at}. {row['directory']} · score {queue['score']:g} · {done} · {used}")
    unread = cast(list[dict[str, str]], made["unreadable"])
    return [*lines, *(f"{row['directory']} · could not be compared" for row in unread)]


def _come_to_the_front(page: Page) -> None:
    """The window's focus event. The viewer then reads its settings again, and a plain browser
    keeps none, so what the page was opened with is put back for that reading."""
    page.evaluate(
        """async () => {
            window.__COPERCEIVE_INITIAL_STATE__ = {annotation_editing: true};
            window.dispatchEvent(new Event('focus'));
            await new Promise((done) => setTimeout(done));
            window.__COPERCEIVE_INITIAL_STATE__ = undefined;
        }"""
    )


def test_the_scenes_are_ranked_after_a_click_and_one_opens_with_its_patch_and_queue(
    browser: Browser, library_viewer: _EditViewer, shots: Path
) -> None:
    """From the keyboard: nothing is asked for before Rank; a run shows where it is, goes on
    while another scene is opened, and is stopped without losing a row; the rest is ranked, a
    folder that is no scene with its reason; the lines are the command's; a scene opens with
    its patch and queue, also when the patch was started after the ranking; a change makes its
    numbers out of date until it is ranked again."""
    viewer = library_viewer
    scene_files = _scene_files(viewer)
    session = _open_edit_page(browser, viewer, editing=True)
    page = session.page
    card = _edit_card(session)
    holding = True
    held: list[Route] = []

    def hold(route: Route) -> None:
        if holding:
            held.append(route)
        else:
            route.continue_()

    page.route(lambda url: f"/{SCENE_NEAR}/review-progress" in url, hold)
    ranked = card.get_by_label("Scenes, highest score first")

    def lines() -> list[str]:
        return ranked.locator("option").all_inner_texts()

    def line_of(scene_id: str) -> str:
        return next((line for line in lines() if scene_id in line), "")

    try:
        _wait_listed(session)
        card.get_by_role("button", name="Show the scenes").press("Enter")
        session.wait_for(lambda: "No scene is ranked yet." in card.inner_text(), "the empty list")
        assert not any("/review-" in url for url in session.requests), session.requests
        card.get_by_label("Patch id to count with").fill("review-1")
        card.get_by_role("button", name="Rank 4 scenes").press("Enter")
        on_its_way = f"Reading scene 2 of 4: {SCENE_NEAR}…"
        session.wait_for(lambda: on_its_way in card.inner_text(), "where the run is")
        session.wait_for(lambda: len(held) == 1, "the held scene asked for")
        page.locator("[role=slider][aria-label=Sample]").press("ArrowRight")
        session.wait_status(f"{SCENE_EDIT} at 100000 µs")
        session.choose_scene(SCENE_SMALL)
        session.wait_status(f"{SCENE_SMALL} at 0 µs")
        session.wait_for(lambda: on_its_way in card.inner_text(), "the run in the new card")
        card.get_by_role("button", name="Stop", exact=True).press("Enter")
        stopped = "Stopped: 1 of 4 scenes read. What was ranked is kept."
        session.wait_for(lambda: stopped in card.inner_text(), "the run stopped")
        assert len(lines()) == 1 and SCENE_EDIT in lines()[0]
        assert not any(f"/{SCENE_SMALL}/review-" in url for url in session.requests)

        holding = False
        _press(session, "Rank 3 of 4 scenes")
        finished = "Finished: 3 scenes read, 1 of them could not be compared."
        session.wait_for(lambda: finished in card.inner_text(), "the run finished")
        assert lines() == _command_lines(viewer)
        assert [line.split(" · ")[0].split(" ")[-1] for line in lines()] == [
            *(SCENE_EDIT, SCENE_NEAR, SCENE_SMALL, SCENE_TORN)
        ]
        ranked.select_option(value=SCENE_TORN)
        assert "This scene could not be compared: " in card.inner_text()
        for theme in ("light", "dark"):
            page.emulate_media(color_scheme=theme)
            page.wait_for_function(f"document.documentElement.dataset.theme === '{theme}'")
            serious = _serious_axe(page, "section[aria-label='Edit boxes']")
            assert serious == [], (theme, serious)

        ranked.select_option(value=SCENE_NEAR)
        ranked.press("Enter")
        session.wait_status(f"{SCENE_NEAR} at 0 µs")
        opened = f"Opened scene {SCENE_NEAR} with patch review-1. Its review queue is below."
        session.wait_for(lambda: opened in card.inner_text(), "the scene's patch open")
        entries = card.get_by_label("Entries, highest score first")
        session.wait_for(lambda: entries.locator("option").count() == 5, "its queue")
        head = card.get_by_role("heading", name="Edit boxes")
        session.wait_for(lambda: _focused(head), "focus on the card")
        assert lines() == _command_lines(viewer), "the list is kept over a change of scene"

        entries.select_option(index=0)
        _press(session, "Mark as reviewed")
        session.wait_for(lambda: "Out of date: " in line_of(SCENE_NEAR), "the old numbers marked")
        assert "0 of 5 reviewed" in line_of(SCENE_NEAR)
        assert "its patch changed after they were counted" in card.inner_text()
        _press(session, "Rank 2 of 4 scenes")
        session.wait_for(lambda: "1 of 5 reviewed" in line_of(SCENE_NEAR), "the new numbers")
        session.wait_for(lambda: "Finished: 2 scenes read" in card.inner_text(), "the run over")
        assert lines() == _command_lines(viewer)

        # Another program changes the other scene's patch while this window is in the back.
        scene = read_scene(viewer.scenes / SCENE_EDIT, points=False)
        gone = {"agent_id": "a", "time_us": 0, "box": {"track_id": "8"}}
        delete: dict[str, object] = {"entry": "edit", "op": "delete", **gone}
        append_entry(viewer.scenes, scene, "review-1", delete, expected_entries=0)
        _come_to_the_front(page)
        session.wait_for(lambda: "Out of date: " in line_of(SCENE_EDIT), "its numbers marked")
        assert "Out of date: " not in line_of(SCENE_NEAR)
        ranked.evaluate("list => list.scrollIntoView({block: 'center'})")
        page.screenshot(path=str(shots / "scenes-to-review.png"))

        ranked.select_option(value=SCENE_SMALL)
        _press(session, "Open scene")
        session.wait_status(f"{SCENE_SMALL} at 0 µs")
        none = f"Opened scene {SCENE_SMALL}. It has no patch review-1, so none was opened"
        session.wait_for(lambda: none in card.inner_text(), "why no patch is open")
        assert card.get_by_label("New patch id").input_value() == "review-1"
        assert not (viewer.scenes / "annotation-patches" / SCENE_SMALL).exists()

        # Started now, the patch is opened from the same line, which still says "as stored".
        _press(session, "Start a patch")
        session.wait_for(lambda: "Out of date: " in line_of(SCENE_SMALL), "the old line marked")
        assert "as stored" in line_of(SCENE_SMALL)
        assert "it had no patch review-1 then" in card.inner_text()
        failed = json.dumps({"detail": "a failure made by the test"})
        page.route(
            lambda url: f"/{SCENE_NEAR}/patches/review-1/history" in url,
            lambda route: route.fulfill(status=500, content_type="application/json", body=failed),
            times=1,
        )
        ranked.select_option(value=SCENE_NEAR)
        _press(session, "Open scene")
        session.wait_status(f"{SCENE_NEAR} at 0 µs")
        unread = f"Scene {SCENE_NEAR} is on screen, but patch review-1 was not opened"
        session.wait_for(lambda: unread in card.inner_text(), "that the patch was not read")
        session.wait_for(lambda: _focused(head), "focus on the card after the failure")
        ranked.select_option(value=SCENE_SMALL)
        _press(session, "Open scene")
        session.wait_status(f"{SCENE_SMALL} at 0 µs")
        opened = f"Opened scene {SCENE_SMALL} with patch review-1. Its review queue is below."
        session.wait_for(lambda: opened in card.inner_text(), "the new patch open")
        session.wait_for(lambda: entries.locator("option").count() == 3, "its queue")

        # A patch deleted by another program: its line is not believed any more.
        (viewer.scenes / "annotation-patches" / SCENE_NEAR / "review-1.json").unlink()
        ranked.select_option(value=SCENE_NEAR)
        _press(session, "Open scene")
        session.wait_status(f"{SCENE_NEAR} at 0 µs")
        none = f"Opened scene {SCENE_NEAR}. It has no patch review-1, so none was opened"
        session.wait_for(lambda: none in card.inner_text(), "that the patch is gone")
        session.wait_for(lambda: "Out of date: " in line_of(SCENE_NEAR), "its line marked")
        assert _scene_files(viewer) == scene_files
        assert session.errors == [], session.errors
    finally:
        page.close()


def test_what_was_typed_and_a_late_refusal_stay_with_the_scene_they_belong_to(
    browser: Browser, library_viewer: _EditViewer
) -> None:
    """A field changed and not applied is back when its patch is opened again. A change whose
    refusal arrives after its scene was left is reported by name, writes nothing into the
    scene on screen, and its values are still there to apply. Values typed for a box that
    another program changed meanwhile are told. A change that was written while its answer was
    lost makes its line in the list out of date. Nothing of this reaches another library."""
    viewer = library_viewer
    session = _open_edit_page(browser, viewer, editing=True)
    page = session.page
    card = _edit_card(session)
    cx = _field(session, "Selected box", "cx")
    held: list[Route] = []
    holding = True

    def hold(route: Route) -> None:
        if holding:
            held.append(route)
        else:
            route.continue_()

    def go_to(scene_id: str) -> None:
        session.choose_scene(scene_id)
        session.wait_status(f"{scene_id} at 0 µs")
        _wait_listed(session)

    def open_with_the_typed_value() -> None:
        _press(session, "Open review-1")
        back = "What you typed here and did not apply is back"
        session.wait_for(lambda: back in card.inner_text(), "the word that it is back")
        _choose_box(session, "car 8 · Vehicle 1")
        session.wait_for(lambda: cx.input_value() == "31", "the typed value")

    page.route(lambda url: f"/{SCENE_EDIT}/patches/review-1/entries" in url, hold)
    try:
        _wait_listed(session)
        _press(session, "Open review-1")
        _choose_box(session, "car 8 · Vehicle 1")
        session.wait_for(lambda: cx.input_value() == "30.000", "car 8's fields")
        cx.fill("31")
        go_to(SCENE_NEAR)
        assert cx.count() == 0 and "What you typed" not in card.inner_text()
        go_to(SCENE_EDIT)
        open_with_the_typed_value()

        _press(session, "Apply changes")
        session.wait_for(lambda: len(held) == 1, "the change on its way")
        go_to(SCENE_NEAR)
        body = json.dumps({"detail": "The patch changed after it was read."})
        held[0].fulfill(status=409, content_type="application/json", body=body)
        said = f"A change in scene {SCENE_EDIT}, patch review-1, was not written: The patch changed"
        session.wait_for(lambda: said in card.inner_text(), "the refusal, by its scene")
        assert card.get_by_role("button", name="Open review-1").count() == 1  # none is open
        _press(session, "Dismiss what was said about another scene")
        session.wait_for(lambda: said not in card.inner_text(), "it dismissed")
        near = viewer.scenes / "annotation-patches" / SCENE_NEAR / "review-1.json"
        assert cast(dict[str, Any], read_document(near))["log"] == [] and viewer.log() == []

        holding = False
        go_to(SCENE_EDIT)
        open_with_the_typed_value()
        _press(session, "Apply changes")
        _wait_entries(session, viewer, 1)
        assert cast(list[float], viewer.log()[0]["center"])[0] == pytest.approx(31.0)

        session.wait_for(lambda: cx.input_value() == "31.000", "the box drawn with its new place")
        cx.fill("32")
        go_to(SCENE_NEAR)
        scene = read_scene(viewer.scenes / SCENE_EDIT, points=False)
        where = {"agent_id": "a", "time_us": 0, "box": {"track_id": "8"}, "frame": "world"}
        theirs: dict[str, object] = {"entry": "edit", "op": "set_center", **where}
        theirs["center"] = [33.0, 0.0, 0.8]
        append_entry(viewer.scenes, scene, "review-1", theirs, expected_entries=1)
        go_to(SCENE_EDIT)
        _press(session, "Open review-1")
        _choose_box(session, "car 8 · Vehicle 1")
        told = "This box changed after you typed here, so the fields show it as it is now. "
        told += "You had typed: x 32, was 31.000."
        session.wait_for(lambda: told in card.inner_text(), "the typed value, told")
        assert cx.input_value() == "33.000"

        # The list counts with the open patch. A change is written, and its answer is lost.
        _press(session, "Show the scenes")
        _press(session, "Rank 4 scenes")
        session.wait_for(lambda: "Finished: 4 scenes read" in card.inner_text(), "the run over")
        listed = card.get_by_label("Scenes, highest score first").locator("option")
        assert "Out of date: " not in "".join(listed.all_inner_texts())
        holding = True
        cx.fill("34")
        _press(session, "Apply changes")
        session.wait_for(lambda: len(held) == 2, "the second change on its way")
        go_to(SCENE_NEAR)
        # The file has the change, as when the server fails after it wrote.
        mine = {**theirs, "center": [34.0, 0.0, 0.8]}
        append_entry(viewer.scenes, scene, "review-1", mine, expected_entries=2)
        held[1].fulfill(status=500, content_type="application/json", body=body)
        unsure = f"The app could not confirm a change in scene {SCENE_EDIT}, patch review-1"
        session.wait_for(lambda: unsure in card.inner_text(), "that it is not confirmed")

        def old_lines() -> list[str]:
            return [line for line in listed.all_inner_texts() if "Out of date: " in line]

        session.wait_for(lambda: len(old_lines()) == 1, "its line checked")
        assert SCENE_EDIT in old_lines()[0] and len(viewer.log()) == 3
        go_to(SCENE_EDIT)
        _press(session, "Open review-1")
        _choose_box(session, "car 8 · Vehicle 1")
        session.wait_for(lambda: cx.input_value() == "34.000", "the change that was written")

        # Another library is opened in this window while a change is on its way.
        cx.fill("35")
        _press(session, "Apply changes")
        session.wait_for(lambda: len(held) == 3, "the third change on its way")
        page.evaluate(
            "window.__COPERCEIVE_DATASET_CHANGED__(location.origin, 'next', 'other', '/other')"
        )
        _wait_listed(session)
        assert "No scene is ranked yet." in card.inner_text()
        with page.expect_response(lambda answer: answer.url.endswith("/review-1/entries")):
            held[2].fulfill(status=409, content_type="application/json", body=body)
        _press(session, "Open review-1")
        session.wait_for(lambda: "Patch review-1: " in card.inner_text(), "the patch open")
        assert "was not written" not in card.inner_text()
        assert "What you typed" not in card.inner_text()
        assert len(viewer.log()) == 3
        assert session.errors == [], session.errors
    finally:
        page.close()


def test_what_was_typed_is_back_after_close_patch_and_only_in_that_patch(
    browser: Browser, edit_viewer: _EditViewer
) -> None:
    """Close patch keeps the note and the form of a new box for that patch: another patch
    opens without them, and they are back when the first one is opened again."""
    viewer = edit_viewer
    create_patch(viewer.scenes, read_scene(viewer.scenes / SCENE_EDIT, points=False), "review-2")
    session = _open_edit_page(browser, viewer, editing=True)
    card = _edit_card(session)
    note = card.locator("input[name='note']")
    new_x = _field(session, "New box", "cx")

    def open_patch(patch_id: str) -> None:
        _wait_listed(session)
        _press(session, f"Open {patch_id}")
        shown = f"Patch {patch_id}: "
        session.wait_for(lambda: shown in card.inner_text(), f"{patch_id} open")

    try:
        open_patch("review-1")
        note.fill("look again")
        _press(session, "Add a box…")
        session.wait_for(lambda: new_x.count() == 1, "the form of a new box")
        new_x.fill("12.5")
        _press(session, "Close patch")
        open_patch("review-2")
        assert (note.input_value(), new_x.count()) == ("", 0)
        assert "What you typed" not in card.inner_text()
        _press(session, "Close patch")
        open_patch("review-1")
        back = "What you typed here and did not apply is back: the form of a new box, the note."
        session.wait_for(lambda: back in card.inner_text(), "the word that it is back")
        assert (note.input_value(), new_x.input_value()) == ("look again", "12.5")
        assert viewer.log() == [] and session.errors == [], session.errors
    finally:
        session.page.close()


def test_a_plan_that_was_only_read_is_not_reported_after_its_scene_was_left(
    browser: Browser, library_viewer: _EditViewer
) -> None:
    """The plan of a copy answers for a patch that another program changed, after the scene was
    left. The person changed nothing, so the card of the next scene reports no change."""
    viewer = library_viewer
    session = _open_edit_page(browser, viewer, editing=True)
    page = session.page
    card = _edit_card(session)
    held: list[Route] = []
    page.route(
        lambda url: f"/{SCENE_EDIT}/patches/review-1/copies" in url,
        lambda route: held.append(route),
    )
    try:
        _wait_listed(session)
        _press(session, "Open review-1")
        _choose_box(session, "car 8 · Vehicle 1")
        _press(session, "Copy to the other agents…")
        session.wait_for(lambda: len(held) == 1, "the plan asked for")
        scene = read_scene(viewer.scenes / SCENE_EDIT, points=False)
        gone = {"agent_id": "a", "time_us": 0, "box": {"track_id": "7"}}
        delete: dict[str, object] = {"entry": "edit", "op": "delete", **gone}
        append_entry(viewer.scenes, scene, "review-1", delete, expected_entries=0)
        session.choose_scene(SCENE_NEAR)
        session.wait_status(f"{SCENE_NEAR} at 0 µs")
        _wait_listed(session)
        with page.expect_response(lambda answer: "/review-1/copies?" in answer.url) as plan:
            held[0].continue_()
        assert plan.value.json()["entries"] == 1
        _press(session, "Open review-1")
        session.wait_for(lambda: "Patch review-1: " in card.inner_text(), "the next patch open")
        assert "was not written" not in card.inner_text()
        assert "could not confirm" not in card.inner_text()
        assert session.errors == [], session.errors
    finally:
        page.close()


def test_where_no_patch_can_be_kept_the_scenes_are_not_ranked(
    browser: Browser, edit_viewer: _EditViewer
) -> None:
    """Scenes of a cluster, an opened bundle or a single folder: the card offers no list, names
    the command and gives the server's reason."""
    session = _open_edit_page(browser, edit_viewer, editing=True)
    page = session.page
    card = _edit_card(session)
    answer: dict[str, object] = {
        "available": False,
        "reason": "A reason made by the test.",
        "patches": [],
    }
    page.route(
        lambda url: url.endswith(f"/{SCENE_EDIT}/patches"),
        lambda route: route.fulfill(content_type="application/json", body=json.dumps(answer)),
    )
    try:
        page.reload(wait_until="networkidle")
        session.wait_status(f"{SCENE_EDIT} at 0 µs")
        _press(session, "Show")
        session.wait_for(lambda: "A reason made by the test." in card.inner_text(), "the reason")
        assert "coperceive patches queue --scenes DIR" in card.inner_text()
        assert card.get_by_role("button", name="Show the scenes").count() == 0
        assert not any("/review-" in url for url in session.requests), session.requests
        assert session.errors == [], session.errors
    finally:
        page.close()


def test_the_card_exports_a_patch_opened_from_the_list_and_stays_closed_once_hidden(
    browser: Browser, library_viewer: _EditViewer
) -> None:
    """The list of scenes and the label export in one card. A patch opened from the list has its
    own dialog, a run that ends meanwhile leaves the dialog open, and Escape gives the focus back
    to the button. Once hidden, the card is closed in the next scene as well and asks for nothing,
    also when the window comes to the front. Shown again it has its rows, and asks whether they
    still hold."""
    session = _open_edit_page(browser, library_viewer, editing=True)
    page = session.page
    card = _edit_card(session)
    ranked = card.get_by_label("Scenes, highest score first")
    held: list[Route] = []
    page.route(
        lambda url: f"/{SCENE_SMALL}/review-progress" in url, lambda route: held.append(route)
    )
    try:
        _wait_listed(session)
        _press(session, "Show the scenes")
        card.get_by_label("Patch id to count with").fill("review-1")
        _press(session, "Rank 4 scenes")
        session.wait_for(lambda: len(held) == 1, "the third scene asked for")
        ranked.select_option(value=SCENE_NEAR)
        _press(session, "Open scene")
        session.wait_status(f"{SCENE_NEAR} at 0 µs")
        opened = f"Opened scene {SCENE_NEAR} with patch review-1."
        session.wait_for(lambda: opened in card.inner_text(), "the scene's patch open")

        _press(session, "Export labels…")
        dialog = page.get_by_role("dialog", name="Export labels")
        why = "one of the datasets whose label format can be written"
        session.wait_for(lambda: why in dialog.inner_text(), "why this scene has no export")
        assert "with patch review-1 applied" in dialog.inner_text()
        asked = [url for url in session.requests if "/label-export" in url]
        assert len(asked) == 1 and f"/{SCENE_NEAR}/patches/review-1/" in asked[0], asked
        held[0].continue_()
        over = "Finished: 4 scenes read"
        session.wait_for(lambda: over in card.inner_text(), "the run over")
        assert dialog.count() == 1
        page.keyboard.press("Escape")
        session.wait_for(lambda: dialog.count() == 0, "the dialog closed")
        opener = card.get_by_role("button", name="Export labels…")
        session.wait_for(lambda: _focused(opener), "focus back on the button")

        _press(session, "Close patch")
        _wait_listed(session)
        _press(session, "Hide")
        shown = card.locator("p, form, li")
        session.wait_for(lambda: shown.count() == 0, "the card closed")
        session.requests.clear()
        session.choose_scene(SCENE_EDIT)
        session.wait_status(f"{SCENE_EDIT} at 0 µs")
        _come_to_the_front(page)
        page.wait_for_timeout(300)
        assert (card.count(), shown.count()) == (1, 0)
        of_the_card = ("/patches", "/review-")
        asked = [url for url in session.requests if any(part in url for part in of_the_card)]
        assert asked == []
        _press(session, "Show")
        _wait_listed(session)
        assert ranked.locator("option").count() == 4
        session.wait_for(
            lambda: any("/review-basis" in url for url in session.requests), "the rows checked"
        )
        assert session.errors == [], session.errors
    finally:
        page.close()


@pytest.fixture
def live_library_viewer(tmp_path: Path) -> Iterator[_LiveViewer]:
    """A live session whose library holds two scenes."""
    for scene in (disagreement_scene(SCENE_NEAR), disagreement_scene(SCENE_SMALL)):
        folder = tmp_path / "library" / scene.scene_id
        write_scene(scene, folder)
        (folder / "COMPLETE.json").write_text("{}\n", encoding="utf-8")
    yield from _serve_live(tmp_path, live_config())


def test_a_run_ends_with_its_rows_kept_when_the_card_goes_away(
    browser: Browser, live_library_viewer: _LiveViewer
) -> None:
    """The setting turned off, and the live session opened, each while a scene is being read:
    the card goes away with its Stop button, so the run ends. Back again, the card says so and
    has its rows. The live session is not among the scenes to rank."""
    live_library_viewer.feed(0, 100)
    page = browser.new_page(viewport={"width": 1400, "height": 900}, reduced_motion="reduce")
    page.add_init_script("window.__COPERCEIVE_INITIAL_STATE__ = {annotation_editing: true};")
    session = _open_live(page, live_library_viewer)
    card = _edit_card(session)
    ranked = card.get_by_label("Scenes, highest score first")
    held: list[Route] = []
    page.route(
        lambda url: f"/{SCENE_SMALL}/review-progress" in url, lambda route: held.append(route)
    )

    def setting(on: bool) -> None:
        page.evaluate(
            "on => window.dispatchEvent("
            "new CustomEvent('coperceive-annotation-editing', {detail: on}))",
            on,
        )

    def ended(text: str) -> None:
        session.wait_for(lambda: card.count() == 1, "the card back")
        session.wait_for(lambda: text in card.inner_text(), "that the run was stopped")
        lines = ranked.locator("option").all_inner_texts()
        assert len(lines) == 1 and SCENE_NEAR in lines[0], lines

    try:
        session.choose_scene(SCENE_NEAR)
        session.wait_status(f"{SCENE_NEAR} at 0 µs")
        session.wait_for(lambda: card.count() == 1, "the card")
        _press(session, "Show")
        _press(session, "Show the scenes")
        _press(session, "Rank 2 scenes")
        session.wait_for(lambda: len(held) == 1, "the second scene asked for")
        setting(False)
        session.wait_for(lambda: card.count() == 0, "the card gone")
        setting(True)
        ended("Stopped: 1 of 2 scenes read. What was ranked is kept.")

        _press(session, "Rank 1 of 2 scenes")
        session.wait_for(lambda: len(held) == 2, "that scene asked for again")
        page.locator("#scene-id").click()
        page.locator("[role=option]", has_text="Live ROS 2 session").click()
        session.wait_status("live:ros2 at")
        session.wait_for(lambda: card.count() == 0, "no card on the live session")
        session.choose_scene(SCENE_NEAR)
        ended("Stopped: 0 of 1 scene read. What was ranked is kept.")
        assert session.errors == [], session.errors
    finally:
        page.close()


def test_a_copy_planned_for_a_patch_that_changed_meanwhile_writes_nothing(
    browser: Browser, propagate_viewer: _EditViewer
) -> None:
    """Another writer appends while the plan is on screen: Add is answered 409, nothing is
    written, the plan goes away because it no longer holds, and the card reads the patch
    again. Asked again, the plan is made from the patch as it is now."""
    viewer = propagate_viewer
    scene = read_scene(viewer.scenes / SCENE_EDIT, points=False)
    session = _open_edit_page(browser, viewer, editing=True)
    card = _edit_card(session)
    try:
        _open_patch_at_box(session, "car 7 · Vehicle 1")
        _press(session, "Copy to the other agents…")
        plan = _plan(session, "Copy car 7")
        moved: dict[str, object] = {
            "entry": "edit",
            "op": "set_center",
            "agent_id": "ego",
            "time_us": 0,
            "box": {"track_id": "7"},
            "frame": "world",
            "center": [1.0, 9.0, 0.75],
        }
        append_entry(viewer.scenes, scene, "review-1", moved, expected_entries=0)
        plan.get_by_role("button", name="Add 2 boxes").click()
        status = card.locator("[role=status]").first
        session.wait_for(lambda: "changed after it was read" in status.inner_text(), "the refusal")
        assert "The viewer read the patch again" in status.inner_text()
        assert len(viewer.log()) == 1
        session.wait_for(lambda: plan.count() == 0, "the old plan gone")
        session.wait_for(
            lambda: not _focused(session.page.locator("body")), "focus kept in the card"
        )
        cx = _field(session, "Selected box", "cx")
        session.wait_for(lambda: cx.input_value() == "1.000", "the other writer's box drawn")
        _press(session, "Copy to the other agents…")
        _plan(session, "Copy car 7").get_by_role("button", name="Add 2 boxes").click()
        session.wait_for(lambda: len(viewer.log()) == 3, "the copies in the file")
        added = apply_patch(scene, load_patch(read_document(viewer.patch))).scene.annotations[4:]
        world = [propagate_to_agent(scene, box, "ego").world for box in added]
        assert [box is not None and box.center for box in world] == [
            pytest.approx((1.0, 9.0, 0.75), abs=1e-9)
        ] * 2
        assert session.errors == [], session.errors
    finally:
        session.page.close()


def test_copy_and_fill_wait_until_a_change_is_drawn(
    browser: Browser, propagate_viewer: _EditViewer
) -> None:
    """After an append the sample on screen is the old one until its patched frame arrives.
    Meanwhile a second press of Mark as keyframe writes nothing, a copy is not planned for a
    box that is about to change, and the card says what it waits for."""
    viewer = propagate_viewer
    session = _open_edit_page(browser, viewer, editing=True)
    page = session.page
    card = _edit_card(session)
    mark = card.get_by_role("button", name="Mark as keyframe")
    copy = card.get_by_role("button", name="Copy to the other agents…")
    plan = card.locator("[role=group].edit-plan")
    held: list[Route] = []
    holding = True

    def hold(route: Route) -> None:
        if holding:
            held.append(route)
        else:
            route.continue_()

    def patched_frame(url: str) -> bool:
        return "/patches/review-1/frame" in url

    try:
        _open_patch_at_box(session, "car 7 · Vehicle 1")
        session.wait_for(lambda: mark.get_attribute("aria-disabled") != "true", "the patch drawn")
        page.route(patched_frame, hold)
        mark.focus()
        page.keyboard.press("Enter")
        session.wait_for(lambda: "Marked the box as a keyframe." in card.inner_text(), "the mark")
        undo = card.get_by_role("button", name="Undo", exact=True)
        session.wait_for(lambda: undo.get_attribute("aria-disabled") != "true", "the answer read")
        session.wait_for(lambda: len(held) > 0, "the patched frame asked for")
        assert "wait until this sample is drawn with the patch as it is now" in card.inner_text()
        for button in (mark, copy):
            assert button.get_attribute("aria-disabled") == "true"
            button.focus()
            page.keyboard.press("Enter")
        page.wait_for_timeout(300)
        assert len(viewer.log()) == 1
        assert plan.count() == 0
        assert _focused(copy)

        holding = False
        for route in held:
            route.continue_()
        session.wait_for(lambda: "This box is a keyframe." in card.inner_text(), "the mark drawn")
        assert "wait until this sample is drawn" not in card.inner_text()
        session.wait_for(lambda: _focused(copy), "focus kept on the button")
        page.keyboard.press("Enter")
        title = _plan(session, "Copy car 7 of Vehicle 1 at 0 µs").locator("h5")
        session.wait_for(lambda: _focused(title), "focus on the plan")
        # A step to a sample without the box takes the plan away, but not the focus.
        page.keyboard.press("ArrowRight")
        session.wait_for(lambda: plan.count() == 0, "the plan gone with its sample")
        head = card.get_by_role("heading", name="Copy and fill")
        session.wait_for(lambda: _focused(head), "focus on the section's heading")
        assert len(viewer.log()) == 1
        assert session.errors == [], session.errors
    finally:
        page.close()


def test_every_place_of_a_long_fill_is_reached_from_the_keyboard(
    browser: Browser, long_track_viewer: _EditViewer
) -> None:
    """A fill of 29 samples lists more places than fit. Its items hold no control, so the
    list itself is a stop for Tab, shows the focus and scrolls to its last reason."""
    viewer = long_track_viewer
    scene = read_scene(viewer.scenes / SCENE_EDIT, points=False)
    marks: list[dict[str, object]] = [
        {
            "entry": "edit",
            "op": "keyframe",
            "agent_id": "ego",
            "time_us": time_us,
            "box": {"track_id": "7"},
        }
        for time_us in (0, 3_000_000)
    ]
    append_step(viewer.scenes, scene, "review-1", marks, expected_entries=0)
    session = _open_edit_page(browser, viewer, editing=True)
    page = session.page
    try:
        _open_patch_at_box(session, "car 7 · Vehicle 1", entries=2)
        _press(session, "Fill between keyframes…")
        plan = _plan(session, "Fill track 7 of Vehicle 1 from 0 to 3000000 µs (3.000 s apart)")
        assert "Adds 28 boxes of class car" in plan.inner_text()
        session.wait_for(lambda: _focused(plan.locator("h5")), "focus on the plan")
        places = plan.get_by_role("list", name="Places")
        assert places.locator("li").count() == 29
        assert places.evaluate("list => list.scrollHeight > list.clientHeight + 40")
        # Set on the element: not every browser makes a scrolling box focusable by itself.
        assert places.get_attribute("tabindex") == "0"
        page.keyboard.press("Tab")
        assert _focused(places)
        assert places.evaluate("list => getComputedStyle(list).outlineStyle") == "solid"
        page.keyboard.press("End")
        at_end = "list => list.scrollTop + list.clientHeight >= list.scrollHeight - 1"
        session.wait_for(lambda: bool(places.evaluate(at_end)), "the last place in view")
        assert f"{SCENE_EDIT} at 0 µs" in session.status()  # the key scrolled the list only
        for theme in ("light", "dark"):
            page.emulate_media(color_scheme=theme)
            page.wait_for_function(f"document.documentElement.dataset.theme === '{theme}'")
            serious = _serious_axe(page, "section[aria-label='Edit boxes']")
            assert serious == [], (theme, serious)
        assert session.errors == [], session.errors
    finally:
        page.close()


# One answer of the server reaches the page after another change (the speed) was drawn and before
# the effects of that drawing ran. The observer's callback runs in the task that drew it; React
# sometimes runs the effects in that task too. The buffer's target follows the speed in an effect,
# so while it is the old one the effects are still to come; otherwise the speed changes again.
_ANSWER_BEFORE_THE_EFFECTS = """
path => {
  const real = window.fetch;
  const target = () => window.__COPERCEIVE_BUFFER_STATS__.target_us;
  window.fetch = async (input, init) => {
    const response = await real(input, init);
    if (!new URL(input, document.baseURI).pathname.endsWith(path)) return response;
    window.fetch = real;
    const body = await response.json();
    await new Promise(drawn => {
      let speed = 1;
      let before = 0;
      const change = () => {
        before = target();
        speed = speed === 1 ? 2 : 1;
        setTimeout(() => window.__COPERCEIVE_PLAYBACK__("speed", speed), 0);
      };
      const seen = new MutationObserver(() => {
        if (target() !== before) return change();
        seen.disconnect();
        drawn();
      });
      const speeds = document.querySelector("[role=group][aria-label=Speed]");
      seen.observe(speeds, { subtree: true, attributeFilter: ["aria-pressed"] });
      change();
    });
    window.__ANSWERED_BEFORE_THE_EFFECTS__ = true;
    return { ok: true, status: response.status, json: () => Promise.resolve(body) };
  };
}
"""


def _focus_goes_to_the_plan(session: _Session, button: str, path: str, title: str) -> None:
    page = session.page
    page.evaluate(_ANSWER_BEFORE_THE_EFFECTS, path)
    _press(session, button)
    plan = _plan(session, title)
    assert page.evaluate("window.__ANSWERED_BEFORE_THE_EFFECTS__") is True
    session.wait_for(lambda: _focused(plan.locator("h5")), "focus on the plan")
    assert session.errors == [], session.errors


def test_a_plan_takes_the_focus_when_its_answer_comes_between_a_drawing_and_its_effects(
    browser: Browser, propagate_viewer: _EditViewer
) -> None:
    """The plan of a copy or a fill takes the focus, whatever else the page was drawing."""
    session = _open_edit_page(browser, propagate_viewer, editing=True)
    try:
        _open_patch_at_box(session, "car 7 · Vehicle 1")
        _focus_goes_to_the_plan(session, "Copy to the other agents…", "/copies", "Copy car 7")
    finally:
        session.page.close()


SUGGEST_RUN = "det-v1"


@pytest.fixture
def suggest_viewer(tmp_path: Path) -> Iterator[_EditViewer]:
    """The four-agent scene with a run of made-up boxes of ``ego``: one on its car 7, three more
    at 0 µs (a car, a truck and a car on the truck's place) and one at 100000 µs. A second,
    empty run comes first in the list. Neither is evaluated."""
    scene = _propagate_scene()

    def row(
        x: float, y: float, score: float, category: str = "car", time_us: int = 0
    ) -> PredictionBox:
        return PredictionBox(
            scene_id=SCENE_EDIT,
            agent_id="ego",
            source="fused",
            time_us=time_us,
            category=category,
            score=score,
            track_id="run-track",
            center=(x, y, 0.75),
            size_lwh=(4.0, 1.8, 1.5),
            box_from_rpy=SE3.identity(),
            frame=BoxFrame.BODY,
        )

    meta = RunMeta(
        run_id=SUGGEST_RUN,
        model="made-up detector 1.0",
        score_note="made-up confidence, 0 to 1",
        categories=("car", "truck"),
        sources=(("fused", "all agents"),),
        created_utc="2026-01-01T00:00:00Z",
    )
    rows = (
        row(6.1, 1.0, 0.9),
        row(20.0, 0.0, 0.8),
        row(30.0, 0.0, 0.7, "truck"),
        row(20.0, 0.0, 0.6, time_us=100_000),
        row(30.5, 0.0, 0.5),
    )
    runs = tmp_path / "scenes" / "predictions"
    write_run(runs, SUGGEST_RUN, meta, rows)
    first = replace(meta, run_id="a-first-run")
    write_run(runs, first.run_id, first, (), scene_ids=(SCENE_EDIT,))
    yield from _serve_edits(tmp_path, scene)


def _run_files(viewer: _EditViewer) -> dict[str, bytes]:
    files = (path for path in (viewer.scenes / "predictions").rglob("*") if path.is_file())
    return {str(path): path.read_bytes() for path in files}


def test_boxes_of_a_run_are_suggested_and_the_accepted_ones_are_one_step_that_names_it(
    browser: Browser, suggest_viewer: _EditViewer
) -> None:
    """From the keyboard: the form starts with the run of the Predictions card and says how to
    see its boxes. They are listed best first, with none ticked and nothing written; one on an
    existing box is not offered and says why, and one on a better suggestion says so and is
    left out of Choose all. The two accepted become add edits with the row's numbers, the run,
    the row and the score, and one Undo takes both back. No scene or run file is written."""
    viewer = suggest_viewer
    before = {**_scene_files(viewer), **_run_files(viewer)}
    scene = read_scene(viewer.scenes / SCENE_EDIT, points=False)
    session = _open_edit_page(browser, viewer, editing=True)
    page = session.page
    card = _edit_card(session)
    show = card.get_by_role("button", name="Show suggestions…")
    try:
        _choose_run(page, session, f"{SUGGEST_RUN} (not evaluated)")
        _open_patch_at_box(session, "car 7 · Vehicle 1")
        session.wait_for(lambda: show.get_attribute("aria-disabled") != "true", "the button ready")
        section = card.get_by_role("region", name="Suggestions from a run")
        assert section.locator("select").first.input_value() == SUGGEST_RUN  # the field Run
        assert "The 3D view draws the boxes of this run" in section.inner_text()
        assert "(by source and score)" in section.inner_text()
        minimum = card.get_by_label("Minimum score (empty: every score)")
        minimum.fill("high")
        show.focus()
        page.keyboard.press("Enter")
        session.wait_for(lambda: "Give a number, or leave it empty" in card.inner_text(), "error")
        assert minimum.get_attribute("aria-invalid") == "true"
        assert not any("/suggestions" in url for url in session.requests)

        minimum.fill("")
        show.focus()
        page.keyboard.press("Enter")
        plan = _plan(session, "Boxes of run det-v1 for Vehicle 1 at 0 µs")
        session.wait_for(lambda: _focused(plan.locator("h5")), "focus on the list's title")
        text = plan.inner_text()
        said = "4 boxes of this output (Vehicle 1, fused): 3 can be added, 1 not"
        assert said in text and "None is chosen. Nothing is written yet." in text
        assert "A box counts as labelled already from BEV IoU 0.5." in text
        assert "ego may not see every one of these boxes." in text
        assert "does not record which version of the scene it was made on" in text
        offered = plan.get_by_role("list", name="Suggested boxes")
        assert offered.locator("li").all_inner_texts() == [
            "Row 1: car, score 0.8 · at 2.0, 20.0, 0.8 m · 4.0 × 1.8 × 1.5 m · yaw 90.0°",
            "Row 2: truck, score 0.7 · at 2.0, 30.0, 0.8 m · 4.0 × 1.8 × 1.5 m · yaw 90.0°"
            " · no box of the prepared scene has this class",
            "Row 4: car, score 0.5 · at 2.0, 30.5, 0.8 m · 4.0 × 1.8 × 1.5 m · yaw 90.0°"
            " · overlaps the suggestion of row 2 (BEV IoU 0.78): add only one of them",
        ]
        others = plan.get_by_role("list", name="Boxes not offered")
        assert "already has a box here: car with track id 7, BEV IoU 0.95" in others.inner_text()
        boxes = plan.get_by_role("checkbox")
        assert [boxes.nth(i).is_checked() for i in range(boxes.count())] == [False] * 3
        plan.get_by_role("button", name="Choose all 2 that do not overlap each other").click()
        assert [boxes.nth(i).is_checked() for i in range(3)] == [True, True, False]
        plan.get_by_role("button", name="Choose none").click()
        add = plan.get_by_role("button", name="Add 0 suggested boxes")
        assert add.get_attribute("aria-disabled") == "true"
        add.focus()
        page.keyboard.press("Enter")
        page.wait_for_timeout(200)
        assert viewer.log() == []

        boxes.first.focus()
        page.keyboard.press("Space")
        plan.get_by_label("Track id for the box of row 1 (optional)").fill("31")
        boxes.nth(1).focus()
        page.keyboard.press("Space")
        looks: tuple[tuple[int, Literal["light", "dark"]], ...] = ((1400, "light"), (760, "dark"))
        for width, theme in looks:
            page.set_viewport_size({"width": width, "height": 900})
            page.emulate_media(color_scheme=theme)
            page.wait_for_function(f"document.documentElement.dataset.theme === '{theme}'")
            serious = _serious_axe(page, "section[aria-label='Edit boxes']")
            assert serious == [], (theme, serious)
            assert plan.evaluate("group => group.scrollWidth <= group.clientWidth + 1"), width
        page.set_viewport_size({"width": 1400, "height": 900})
        plan.get_by_role("button", name="Add 2 suggested boxes").focus()
        page.keyboard.press("Enter")
        session.wait_for(lambda: len(viewer.log()) == 2, "two entries in the file")
        path = viewer.scenes / "predictions" / SUGGEST_RUN / SCENE_EDIT / "boxes.parquet"
        for entry, row, score, track in zip(
            viewer.log(), (1, 2), (0.8, 0.7), ("31", None), strict=True
        ):
            assert (entry["op"], entry["group"], entry["track_id"]) == ("add", "e1", track)
            assert entry["prediction"] == {
                "run_id": SUGGEST_RUN,
                "model": "made-up detector 1.0",
                "agent_id": "ego",
                "source": "fused",
                "boxes_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "row": row,
                "score": score,
            }
        added = apply_patch(scene, load_patch(read_document(viewer.patch))).scene.annotations[4:]
        assert [(box.category, box.center, box.frame) for box in added] == [
            ("car", (20.0, 0.0, 0.75), BoxFrame.BODY),
            ("truck", (30.0, 0.0, 0.75), BoxFrame.BODY),
        ]
        line = "Edits e1 to e2, one step: added 2 boxes from run det-v1"
        session.wait_for(
            lambda: _history(session) == [f"{line} · Vehicle 1 at 0 µs · applied"], "the step"
        )
        status = card.locator("[role=status]").first
        assert "Added 2 boxes from run det-v1 in one step." in status.inner_text()
        session.wait_for(lambda: _focused(show), "focus back on the button")
        session.wait_for(
            lambda: any(text.startswith("truck (no track id)") for text in _box_options(session)),
            "the accepted boxes drawn, to edit like any other",
        )

        _press(session, "Undo")
        session.wait_for(lambda: _history(session)[-1] == "Undo u3 of e1 to e2", "one undo")
        assert apply_patch(scene, load_patch(read_document(viewer.patch))).scene == scene
        assert {**_scene_files(viewer), **_run_files(viewer)} == before
        assert session.errors == [], session.errors
    finally:
        page.close()


def test_a_box_chosen_in_the_edit_list_takes_the_place_of_a_clicked_prediction(
    browser: Browser, suggest_viewer: _EditViewer
) -> None:
    """A click on a drawn box of the run opens its card; choosing a box in the list of the Edit
    boxes card then closes it, so the card on screen is always the one of the box in the form."""
    session = _open_edit_page(browser, suggest_viewer, editing=True)
    page = session.page
    try:
        _choose_run(page, session, f"{SUGGEST_RUN} (not evaluated)")
        _open_patch_at_box(session, "car 7 · Vehicle 1")
        page.locator("canvas.viewer-canvas").focus()
        box = (2.0, 20.0, 0.75)  # row 1 of the run, which no box of the scene stands near
        _, in_orbit = _on_screen(session, box)
        page.keyboard.press("2")
        session.wait_for(lambda: abs(_on_screen(session, box)[1] - in_orbit) > 20, "bird's-eye")
        _click_world(session, box)
        clicked = page.locator(".eval-status-unscored")
        session.wait_for(lambda: clicked.count() == 1, "the card of the prediction")
        _choose_box(session, "car 7 · Vehicle 1")
        session.wait_for(lambda: clicked.count() == 0, "the card of the prediction to close")
        assert session.errors == [], session.errors
    finally:
        page.close()


def test_suggestions_take_the_focus_when_they_come_between_a_drawing_and_its_effects(
    browser: Browser, suggest_viewer: _EditViewer
) -> None:
    session = _open_edit_page(browser, suggest_viewer, editing=True)
    try:
        _choose_run(session.page, session, f"{SUGGEST_RUN} (not evaluated)")
        _open_patch_at_box(session, "car 7 · Vehicle 1")
        title = "Boxes of run det-v1 for Vehicle 1 at 0 µs"
        _focus_goes_to_the_plan(session, "Show suggestions…", "/suggestions", title)
    finally:
        session.page.close()


def test_a_list_that_was_answered_out_of_sight_does_not_take_the_focus_later(
    browser: Browser, suggest_viewer: _EditViewer
) -> None:
    """The user goes to another sample before the suggestions come. They are listed when the user
    steps back, but the focus stays where the user is."""
    session = _open_edit_page(browser, suggest_viewer, editing=True)
    page = session.page
    held: list[Route] = []
    try:
        _choose_run(page, session, f"{SUGGEST_RUN} (not evaluated)")
        _open_patch_at_box(session, "car 7 · Vehicle 1")
        page.route(lambda url: "/suggestions" in url, lambda route: held.append(route))
        _press(session, "Show suggestions…")
        session.wait_for(lambda: len(held) == 1, "the question")
        slider = page.get_by_role("slider", name="Sample")
        slider.focus()
        page.keyboard.press("ArrowRight")
        session.wait_for(lambda: f"{SCENE_EDIT} at 100000 µs" in session.status(), "next sample")
        with page.expect_response(lambda response: "/suggestions" in response.url) as answer:
            held[0].continue_()
        answer.value.finished()
        show = _edit_card(session).get_by_role("button", name="Show suggestions…")
        session.wait_for(lambda: show.get_attribute("aria-disabled") != "true", "answer read")
        assert _focused(slider)
        page.keyboard.press("ArrowLeft")
        _plan(session, "Boxes of run det-v1 for Vehicle 1 at 0 µs")
        two_frames = "() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))"
        page.evaluate(f"({two_frames})().then(() => null)")
        assert _focused(slider)
        assert session.errors == [], session.errors
    finally:
        page.close()


def test_suggestions_for_another_agent_are_carried_and_a_stale_list_writes_nothing(
    browser: Browser, suggest_viewer: _EditViewer
) -> None:
    """A box of Vehicle 1 is offered for Drone 1 in the drone's body frame, by the two poses.
    While the list is on screen another writer appends: Add is answered 409, nothing is
    written, the list goes away and focus stays in the card. A step to another sample takes a
    list away too, and an answer that comes after the form changed is not shown."""
    viewer = suggest_viewer
    scene = read_scene(viewer.scenes / SCENE_EDIT, points=False)
    session = _open_edit_page(browser, viewer, editing=True)
    card = _edit_card(session)
    show = card.get_by_role("button", name="Show suggestions…")
    try:
        _choose_run(session.page, session, f"{SUGGEST_RUN} (not evaluated)")
        _open_patch_at_box(session, "car 7 · Vehicle 1")
        card.get_by_label("Add for agent").select_option(label="Drone 1")
        card.get_by_label("Predicted class").select_option("truck")
        _press(session, "Show suggestions…")
        plan = _plan(session, "Boxes of run det-v1 for Drone 1 at 0 µs")
        assert "carried to uav by the two agents' poses" in plan.inner_text()
        assert "its class is car, and you asked for truck." in plan.inner_text()
        plan.get_by_role("button", name="Choose all 1").click()
        append_entry(
            viewer.scenes,
            scene,
            "review-1",
            {
                "entry": "edit",
                "op": "delete",
                "agent_id": "mast",
                "time_us": 0,
                "box": {"track_id": "7"},
            },
            expected_entries=0,
        )
        plan.get_by_role("button", name="Add 1 suggested box").click()
        status = card.locator("[role=status]").first
        session.wait_for(lambda: "changed after it was read" in status.inner_text(), "the refusal")
        assert len(viewer.log()) == 1
        session.wait_for(lambda: plan.count() == 0, "the old list gone")
        session.wait_for(lambda: _focused(show), "focus on the button")

        _press(session, "Show suggestions…")
        plan = _plan(session, "Boxes of run det-v1 for Drone 1")
        plan.get_by_role("checkbox").first.check()
        plan.get_by_role("button", name="Add 1 suggested box").click()
        session.wait_for(lambda: len(viewer.log()) == 2, "the box in the file")
        added = apply_patch(scene, load_patch(read_document(viewer.patch))).scene.annotations[-1]
        assert (added.agent_id, added.category, added.track_id) == ("uav", "truck", None)
        # World (2, 30, 0.75), seen from the drone at (0, 0, 20), which is not turned.
        assert added.frame is BoxFrame.BODY
        assert added.center == pytest.approx((2.0, 30.0, -19.25), abs=1e-9)
        line = "Edit e2: added a box of class truck from run det-v1 (score 0.7)"
        session.wait_for(lambda: _history(session)[-1].startswith(line), "the run in the history")

        _press(session, "Show suggestions…")
        plan = _plan(session, "Boxes of run det-v1 for Drone 1")
        assert "already accepted, as edit e2." in plan.inner_text()
        _go_to_sample(session, "ArrowRight", 100_000)
        session.wait_for(lambda: plan.count() == 0, "the list gone with its sample")

        asked = "**/patches/review-1/suggestions*"
        held: list[Route] = []

        def hold(route: Route) -> None:
            held.append(route)

        session.page.route(asked, hold)
        _press(session, "Show suggestions…")
        session.wait_for(lambda: len(held) == 1, "the question on its way")
        card.get_by_label("Predicted class").select_option("car")
        held.pop().continue_()
        session.wait_for(lambda: show.get_attribute("aria-disabled") != "true", "the late answer")
        assert plan.count() == 0
        session.page.unroute(asked)
        _press(session, "Show suggestions…")
        plan = _plan(session, "Boxes of run det-v1 for Drone 1 at 100000 µs")
        assert "1 box of this output (Vehicle 1, fused): 1 can be added." in plan.inner_text()
        assert session.errors == [], session.errors
    finally:
        session.page.close()


# -- fault studio ---------------------------------------------------------------------------

# Served with a token, so the page's own requests are checked for it (made up for the test).
STUDIO_TOKEN = "studio-test-token"
STUDIO_AUTH = {"Authorization": f"Bearer {STUDIO_TOKEN}"}


@pytest.fixture(scope="module")
def studio_url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """tests/fault_studio_fixture.py: three agents with LiDAR sweeps, a clean and a faulted run,
    and a second scene without car-2."""
    bundle = _bundle_dir()
    if bundle is None:
        _unavailable("no web bundle: set COPERCEIVE_WEB_DIST to a vite build directory")
    scenes = tmp_path_factory.mktemp("studio") / "scenes"
    write_studio_set(scenes)
    app = create_app(root=scenes, token=STUDIO_TOKEN, static=bundle)
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, name="viewer-studio-e2e", daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started, "uvicorn did not start"
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)


def _studio(
    browser: Browser,
    url: str,
    *,
    setting: bool | None,
    editing: bool = False,
    desktop: bool = False,
) -> _Session:
    """The viewer with the setting on or off, or (None) as it is for somebody who never touched
    it: in a browser page, or in the app's viewer window."""
    page = browser.new_page(viewport={"width": 1400, "height": 900})
    page.add_init_script(f"sessionStorage.setItem('coperceive-token', {json.dumps(STUDIO_TOKEN)});")
    state = {"annotation_editing": editing}
    if setting is not None:
        state["fault_studio"] = setting
    # A page that `coperceive serve` serves has no saved settings at all.
    if setting is not None or editing:
        page.add_init_script(f"window.__COPERCEIVE_INITIAL_STATE__ = {json.dumps(state)};")
    if desktop:
        page.add_init_script(STUDIO_DESKTOP_JS)
    session = _Session(page, url)
    page.goto(f"{url}/#/viewer", wait_until="networkidle")
    session.wait_status(f"{SCENE_STUDIO} at 0 µs")
    return session


# A model the list names, whatever plugins the test environment has.
STUDIO_MODEL: dict[str, object] = {
    "key": "default",
    "title": "Test model",
    "faults": "applied",
    "reason": None,
    "summary": "Faults can be applied to this model",
    "repairs": [],
}


def _list_models(page: Page, *models: dict[str, object], error: str | None = None) -> None:
    """Answer the page's question for the server's models with these, in one plugin, or with a
    plugin that cannot be read for the reason ``error``."""
    plugin: dict[str, object] = {"name": "fake", "error": error, "models": models}
    listing: dict[str, object] = {
        "format": "coperceive-fault-models",
        "format_version": 1,
        "plugins": [plugin] if models or error else [],
        "repairs": [],
    }
    body = json.dumps(listing)

    def answer(route: Route) -> None:
        route.fulfill(status=200, content_type="application/json", body=body)

    page.route(lambda url: url.endswith("/api/fault-studio/models"), answer)


def _overlay(session: _Session) -> dict[str, Any]:
    """The studio's group on the stage: its key, whether it is shown, and each part's positions."""
    return cast(
        dict[str, Any],
        session.page.evaluate(
            """() => {
                const stage = window.__COPERCEIVE_STAGE__;
                const group = stage.faultPreview;
                const parts = {};
                for (const child of group.children) {
                    const at = child.geometry.getAttribute('position');
                    parts[child.userData.part] = Array.from(at.array);
                }
                return {key: group.userData.key, visible: group.visible, parts,
                        recorded: stage.points.material.visible};
            }"""
        ),
    )


def _moved(points: bytes, move: dict[str, float]) -> list[float]:
    """``R · p + t`` of the move for each world point, in float64, then float32 as drawn."""
    w, x, y, z = move["qw"], move["qx"], move["qy"], move["qz"]
    out: list[float] = []
    for px, py, pz in struct.iter_unpack("<3f", points):
        tx, ty, tz = 2 * (y * pz - z * py), 2 * (z * px - x * pz), 2 * (x * py - y * px)
        rx = px + w * tx + (y * tz - z * ty) + move["tx"]
        ry = py + w * ty + (z * tx - x * tz) + move["ty"]
        rz = pz + w * tz + (x * ty - y * tx) + move["tz"]
        out += list(struct.unpack("<3f", struct.pack("<3f", rx, ry, rz)))
    return out


def _sent_points(session: _Session, answer: dict[str, Any], *, ego: bool) -> list[float]:
    """The points route's sweeps of the answer's sent sensors, moved as the answer says."""
    expected: list[float] = []
    for agent in answer["agents"]:
        if agent["ego"] and not ego:
            continue
        for sensor in agent["sensors"]:
            if not (sensor["sent"] and sensor["recorded"] and sensor["move"] and sensor["points"]):
                continue
            query = (
                f"time_us={sensor['data_time_us']}&agent_id={agent['agent_id']}"
                f"&sensor_id={sensor['sensor_id']}"
            )
            points = session.page.request.get(
                f"{session.base}/api/scenes/{SCENE_STUDIO}/points?{query}", headers=STUDIO_AUTH
            ).body()
            expected += _moved(points, sensor["move"])
    return expected


def _preview_after(session: _Session, action: Callable[[], None], has: str) -> dict[str, Any]:
    """The body of the preview request the page sends after ``action`` with ``has`` in its spec,
    checked for the token and the request header, and the route's answer to that same body."""
    with session.page.expect_request(
        lambda request: (
            request.method == "POST"
            and request.url.endswith(f"/{SCENE_STUDIO}/fault-preview")
            and has in json.loads(request.post_data or "{}").get("spec", "")
        )
    ) as sent:
        action()
    headers = sent.value.all_headers()
    assert headers.get("authorization") == f"Bearer {STUDIO_TOKEN}", headers
    assert headers.get("x-coperceive-request") == "1", headers
    body = cast(dict[str, Any], sent.value.post_data_json)
    response = session.page.request.post(
        f"{session.base}/api/scenes/{SCENE_STUDIO}/fault-preview",
        data=json.dumps(body),
        headers={**STUDIO_AUTH, "Content-Type": "application/json", "X-Coperceive-Request": "1"},
    )
    assert response.ok, response.text()
    return cast(dict[str, Any], response.json())


def test_the_fault_studio_is_there_unless_it_is_turned_off_and_asks_nothing_until_shown(
    browser: Browser, studio_url: str
) -> None:
    off = _studio(browser, studio_url, setting=False)
    try:
        assert off.page.locator("summary", has_text="Fault studio").count() == 0
        assert not any("fault-" in url for url in off.requests), off.requests
        assert off.errors == [], off.errors
    finally:
        off.page.close()
    # Turned on, and as it is for somebody who never touched the setting.
    for setting in (True, None):
        on = _studio(browser, studio_url, setting=setting)
        try:
            toggle = on.page.get_by_role("switch", name="Show fault studio")
            assert toggle.get_attribute("aria-checked") == "false"
            on.page.wait_for_timeout(500)
            assert not any("fault-" in url for url in on.requests), on.requests
            _preview_after(on, toggle.click, "")
            assert any("/api/fault-studio/models" in url for url in on.requests), on.requests
            assert on.errors == [], on.errors
        finally:
            on.page.close()


@pytest.mark.parametrize("desktop", [False, True])
def test_the_fault_studio_says_what_an_empty_model_list_means(
    browser: Browser, studio_url: str, desktop: bool
) -> None:
    """No model plugin beside the server, as in the packaged app: the panel says so, that the
    preview works, and in the app where the model and the repair of a job are chosen. A page in
    a browser has no main window and is not sent there."""
    session = _studio(browser, studio_url, setting=True, desktop=desktop)
    page = session.page
    try:
        _list_models(page)
        _preview_after(session, page.get_by_role("switch", name="Show fault studio").click, "")
        body = page.locator(".fault-body")
        none = "so there is no model to choose here. The preview needs none:"
        session.wait_for(lambda: none in body.inner_text(), "the note under the empty list")
        text = body.inner_text()
        whose = "This app has no" if desktop else "The server of this page has no"
        assert f"{whose} model plugin installed" in text
        assert "Without a model there is no repair to choose here." in text
        chosen = "Choose the model of a job or a sweep in the main window, from the cluster's list."
        assert (chosen in text) is desktop
        assert ("Type its name in the main window." in text) is desktop
        assert "Choose a model: a repair method must read" not in text
        assert body.get_by_label("Model", exact=True).locator("option").count() == 1
        assert body.get_by_label("Repair", exact=True).is_disabled()
        status = page.locator(".fault-studio [role=status]").first
        session.wait_for(lambda: "What a model would be sent" in status.inner_text(), "a preview")
        serious = cast(list[dict[str, Any]], _serious_axe(page, ".fault-body"))
        assert serious == [], [(v["id"], [n["target"] for n in v["nodes"]]) for v in serious]
        assert session.errors == [], session.errors
    finally:
        page.close()


@pytest.mark.parametrize(
    ("models", "error", "said"),
    [
        (
            [],
            "No module named 'missing'",
            "The model plugin fake cannot be read: No module named 'missing'. Reinstall it beside "
            "the server of this page. The preview works without a model.",
        ),
        (
            [
                {
                    **STUDIO_MODEL,
                    "faults": "refused",
                    "reason": "It reads raw files.",
                    "summary": "Faults cannot be applied to this model",
                }
            ],
            None,
            "Test model: Faults cannot be applied to this model. It reads raw files.",
        ),
    ],
    ids=["unreadable", "refused"],
)
def test_the_fault_studio_says_why_no_listed_model_can_be_chosen(
    browser: Browser,
    studio_url: str,
    models: list[dict[str, object]],
    error: str | None,
    said: str,
) -> None:
    """A plugin is there, but it cannot be read or faults cannot reach its model: the panel gives
    that reason, not that no plugin is installed, and Repair asks for no choice of a model."""
    session = _studio(browser, studio_url, setting=True)
    page = session.page
    try:
        _list_models(page, *models, error=error)
        _preview_after(session, page.get_by_role("switch", name="Show fault studio").click, "")
        body = page.locator(".fault-body")
        session.wait_for(lambda: said in body.inner_text(), "the reason under the list")
        text = body.inner_text()
        assert "no model plugin installed" not in text
        assert "Without a model there is no repair to choose here." in text
        assert "Choose a model: a repair method must read" not in text
        assert session.errors == [], session.errors
    finally:
        page.close()


def test_the_fault_studio_previews_two_faults_a_seed_and_a_reset_as_the_route_answers(
    browser: Browser, studio_url: str
) -> None:
    """The ego listed and disabled with the reason, two faults on car-2, another seed, the three
    ways to show it, reset, and the clean and faulted runs compared. The switch, the lists, the
    first fields and Reset are reached with Tab and used from the keyboard (the agent and the
    other fields are set with the mouse's equivalents). The drawn points are the points route's
    sweeps moved as the route's answer says."""
    session = _studio(browser, studio_url, setting=True)
    page = session.page
    try:
        _list_models(page, STUDIO_MODEL)
        toggle = page.get_by_role("switch", name="Show fault studio")

        def turn_on() -> None:
            toggle.focus()
            page.keyboard.press("Enter")

        first = _preview_after(session, turn_on, "")
        assert first["ego_agent_id"] == "car-1"
        status = page.locator(".fault-studio [role=status]")
        session.wait_for(lambda: "What a model would be sent at 0 µs" in status.inner_text(), "it")

        agent = page.get_by_label("Agent to fault", exact=True)
        ego = agent.locator("option[value='car-1']")
        assert ego.is_disabled() and "(ego: never faulted)" in ego.inner_text()
        reason = "is the ego (the first agent of the scene): faults are never applied to it"
        assert reason in page.locator(".fault-studio").inner_text()
        agent.select_option("car-2")
        assert agent.input_value() == "car-2"

        def tab_to(label: str) -> None:
            page.keyboard.press("Tab")
            field = page.locator(".fault-studio").get_by_label(label, exact=True)
            assert field.evaluate("node => node === document.activeElement"), label

        toggle.focus()
        tab_to("Model")
        tab_to("Agent to fault")
        tab_to("Leave the agent out of every frame (drop; no other fault applies then)")
        tab_to("Pose offset x (m, world x)")
        page.keyboard.type("1.5")
        for label in ("Pose offset y (m, world y)", "Pose offset z (m, world z)"):
            tab_to(label)
        tab_to("Pose offset yaw (deg, about world z)")
        answer = _preview_after(session, lambda: page.keyboard.type("90"), '"pose_offset_yaw":90')
        assert json.loads(answer["spec"]) == {
            "agents": {"car-2": {"pose_offset_x": 1.5, "pose_offset_yaw": 90.0}},
            "format": "coperceive-fault-spec",
            "format_version": 2,
            "seed": 0,
        }
        car2 = page.locator(".fault-agents li[data-agent='car-2']")
        session.wait_for(lambda: "yaw 90.00°" in car2.inner_text(), "car-2's pose error")
        assert "pose error x 1.50 m, y 0.00 m, z 0.00 m" in car2.inner_text()
        session.wait_for(lambda: page.locator("code.fault-spec").inner_text() == answer["spec"], "")
        sent = next(row for row in answer["agents"] if row["agent_id"] == "car-2")["sent_pose"]
        assert (sent["tx"], sent["ty"], sent["tz"]) == (11.5, 0.0, 0.0)

        def drawn(expected: list[float], recorded: bool) -> bool:
            shown = _overlay(session)
            got = shown["parts"].get("points", [])
            return (
                shown["key"] == f"{SCENE_STUDIO}|0"
                and shown["visible"]
                and shown["recorded"] is recorded
                and len(got) == len(expected)
                and all(abs(a - b) <= 1e-4 for a, b in zip(got, expected, strict=True))
            )

        both = _sent_points(session, answer, ego=False)
        assert len(both) == 2 * 4 * 3  # car-2 and rsu, four points each
        session.wait_for(lambda: drawn(both, True), "the sent sweeps over the recorded ones")
        assert _overlay(session)["parts"]["link"] == [10, 0, 0, 11.5, 0, 0]

        seeded = _preview_after(
            session, lambda: page.get_by_label("Seed (a whole number ≥ 0)").fill("5"), '"seed":5'
        )
        assert '"seed":5' in seeded["spec"]
        show = page.locator(".fault-studio").get_by_role("group", name="Show")
        show.get_by_role("button", name="As sent").click()
        every = _sent_points(session, seeded, ego=True)
        session.wait_for(lambda: drawn(every, False), "only what the model would be sent")
        show.get_by_role("button", name="Recorded").click()
        session.wait_for(lambda: _overlay(session)["parts"] == {}, "the overlay to go")
        assert _overlay(session)["recorded"] is True

        def reset_from_keyboard() -> None:
            page.get_by_role("button", name="Reset faults and seed").focus()
            page.keyboard.press("Enter")

        reset = _preview_after(session, reset_from_keyboard, "")
        assert reset["spec"] == "seed=0"
        session.wait_for(lambda: "pose error" not in car2.inner_text(), "the reset")
        assert page.get_by_label("Pose offset x (m, world x)").input_value() == ""

        assert page.get_by_label("Repair", exact=True).is_disabled()
        panel = page.locator(".fault-studio").inner_text()
        assert "Choose a model: a repair method must read" in panel
        page.get_by_role("button", name="Compare in Model comparison").click()
        run = page.locator("#prediction-run")
        session.wait_for(lambda: run.inner_text().strip() == STUDIO_CLEAN, "the clean run")
        comparing = page.get_by_role("switch", name="Show model comparison")
        assert comparing.get_attribute("aria-checked") == "true"
        # The block's own controls; its Show switch is the viewer's shared EyeToggle.
        serious = cast(list[dict[str, Any]], _serious_axe(page, ".fault-body"))
        assert serious == [], [(v["id"], [n["target"] for n in v["nodes"]]) for v in serious]
        assert session.errors == [], session.errors
    finally:
        page.close()


def test_the_fault_studio_keeps_faults_with_the_scene_they_were_set_on(
    browser: Browser, studio_url: str
) -> None:
    """Faults set on car-2 of one scene are not sent on a scene without car-2: that scene starts
    with no faults, and its previews are answered rather than refused for an unknown agent."""
    session = _studio(browser, studio_url, setting=True)
    page = session.page
    try:
        toggle = page.get_by_role("switch", name="Show fault studio")
        _preview_after(session, toggle.click, "")
        page.get_by_label("Agent to fault", exact=True).select_option("car-2")
        offset = page.get_by_label("Pose offset x (m, world x)")
        _preview_after(session, lambda: offset.fill("1.5"), "car-2")
        other: list[str] = []

        def record(request: Any) -> None:
            if request.method == "POST" and request.url.endswith(
                f"/{SCENE_STUDIO_B}/fault-preview"
            ):
                other.append(request.post_data or "")

        page.on("request", record)
        session.choose_scene(SCENE_STUDIO_B)
        status = page.locator(".fault-studio [role=status]")
        done = "What a model would be sent at"
        session.wait_for(lambda: done in status.inner_text(), "the preview of the other scene")
        # The first answer names the ego; a request with an old block would follow it.
        page.wait_for_timeout(600)
        assert done in status.inner_text(), status.inner_text()
        assert other and not any("car-2" in body for body in other), other
        assert offset.input_value() == ""
        assert page.locator(".fault-agents li[data-agent='car-3']").count() == 1
        # Back on the first scene, its own faults are there again.
        page.locator("#scene-id").click()
        page.get_by_role("option", name=SCENE_STUDIO, exact=True).click()
        session.wait_status(f"{SCENE_STUDIO} at")
        session.wait_for(lambda: offset.input_value() == "1.5", "the first scene's faults again")
        assert session.errors == [], session.errors
    finally:
        page.close()


# The app's viewer window: the bridge commands are answered here and kept on record. The shell's
# own checks and the main window are not played (studio_job.rs, newExperimentScreen.test.ts and
# newSweepScreen.test.ts). As in the shell, a sweep is never noted as a planned job.
STUDIO_DESKTOP_JS = """
(() => {
  window.__COPERCEIVE_VIEWER_WINDOW__ = true;
  window.__STUDIO_TEST__ = { calls: [], notes: { planned: null, jobs: [] }, refuse: "" };
  const test = window.__STUDIO_TEST__;
  window.__TAURI_EVENT_PLUGIN_INTERNALS__ = { unregisterListener: () => {} };
  window.__TAURI_INTERNALS__ = {
    transformCallback: () => 1,
    unregisterCallback: () => {},
    metadata: { currentWindow: { label: "viewer" }, currentWebview: { label: "viewer" } },
    invoke: async (cmd, args) => {
      const name = cmd.replace("plugin:viewer-bridge|", "");
      if (name.startsWith("viewer_studio")) test.calls.push([name, args ?? null]);
      if (name === "viewer_get_preferences") return { fault_studio: true };
      if (name === "viewer_studio_jobs") return test.notes;
      if (name === "viewer_studio_job") {
        if (test.refuse) throw test.refuse;
        const job = args.request && !args.request.sweep;
        if (job) test.notes = { ...test.notes, planned: args.request };
        return true;
      }
      return null;
    },
  };
})();
"""


def _studio_calls(page: Page, name: str) -> list[Any]:
    calls = cast(list[list[Any]], page.evaluate("() => window.__STUDIO_TEST__.calls"))
    return [args for called, args in calls if called == name]


def _studio_notes(page: Page, notes: dict[str, Any]) -> None:
    """The shell noted a job: it holds the new notes and sends its fixed event, nothing more."""
    page.evaluate(
        """(notes) => {
            window.__STUDIO_TEST__.notes = notes;
            window.dispatchEvent(new Event('coperceive-studio-jobs'));
        }""",
        notes,
    )


def test_the_fault_studio_hands_a_job_over_and_shows_its_run_beside_the_clean_one(
    browser: Browser, studio_url: str
) -> None:
    """In the app's viewer window, from the keyboard: a fault, the request to the main window
    exactly as the server wrote the spec, each state of the job from the notes with no polling,
    and the run with exactly these faults compared with its clean run."""
    page = browser.new_page(viewport={"width": 1400, "height": 900})
    page.add_init_script(f"sessionStorage.setItem('coperceive-token', {json.dumps(STUDIO_TOKEN)});")
    page.add_init_script(STUDIO_DESKTOP_JS)
    session = _Session(page, studio_url)
    try:
        page.goto(f"{studio_url}/#/viewer", wait_until="networkidle")
        session.wait_status(f"{SCENE_STUDIO} at 0 µs")
        toggle = page.get_by_role("switch", name="Show fault studio")
        toggle.wait_for()
        assert page.evaluate("() => window.__STUDIO_TEST__.calls") == []

        def press(name: str) -> None:
            page.get_by_role("button", name=name, exact=True).focus()
            page.keyboard.press("Enter")

        def turn_on() -> None:
            toggle.focus()
            page.keyboard.press("Enter")

        _preview_after(session, turn_on, "")
        block = page.get_by_role("group", name="Detections of these faults")
        job_button = page.get_by_role("button", name="Set up a job for these faults…")
        assert job_button.is_disabled()
        assert "The preview above is instant and runs no model" in block.inner_text()
        page.get_by_label("Agent to fault", exact=True).select_option("car-2")
        offset = page.get_by_label("Pose offset x (m, world x)")
        offset.focus()
        answer = _preview_after(session, lambda: page.keyboard.type("1"), '"pose_offset_x":1')
        session.wait_for(job_button.is_enabled, "the job button")

        # Reached with Tab, used with Enter.
        page.get_by_role("button", name="Copy fault spec").focus()
        page.keyboard.press("Tab")
        assert job_button.evaluate("node => node === document.activeElement")
        page.keyboard.press("Enter")
        session.wait_for(lambda: "Planned: a faulted job" in block.inner_text(), "the plan")
        request = {
            "scene_id": SCENE_STUDIO,
            "plugin": None,
            "model": None,
            "spec": answer["spec"],
            "repair": None,
        }
        assert _studio_calls(page, "viewer_studio_job") == [{"request": request}]
        assert "New experiment is open in the main window." in block.inner_text()

        job: dict[str, Any] = {
            "request": {**request, "plugin": "fake", "model": "default"},
            "repair_options": [],
            "job_id": "4242",
            "plan_id": "plan-7",
            "server_name": "Cluster A",
            "queue_reason": "Priority",
            "exit_code": None,
            "read_at": int(time.time() * 1000),
            "followed": True,
        }
        line = block.locator("li")
        states = (("pending", "queued (Priority), read at "), ("running", "running, read at "))
        for state, said in states:
            _studio_notes(page, {"planned": None, "jobs": [{**job, "state": state}]})
            words = f"Faulted job 4242 (fake default) on Cluster A: {said}"
            session.wait_for(lambda words=words: words in line.inner_text(), state)
        assert "Planned:" not in block.inner_text()

        # A later reading of the same state changes the line and is not announced.
        news = block.locator("[aria-live=polite]")
        assert (news.text_content() or "").endswith("Faulted job 4242: running.")
        page.evaluate(
            """() => {
                window.__STUDIO_TEST__.told = 0;
                const count = (changes) => { window.__STUDIO_TEST__.told += changes.length; };
                const region = document.querySelector('.fault-jobs');
                const every = { childList: true, subtree: true, characterData: true };
                new MutationObserver(count).observe(region, every);
            }"""
        )
        before = line.inner_text()
        later = {**job, "state": "running", "read_at": job["read_at"] + 60_000}
        _studio_notes(page, {"planned": None, "jobs": [later]})
        session.wait_for(lambda: line.inner_text() != before, "the time of the later reading")
        assert page.evaluate("() => window.__STUDIO_TEST__.told") == 0
        closed = {**job, "state": "running", "followed": False}
        _studio_notes(page, {"planned": None, "jobs": [closed]})
        session.wait_for(lambda: "It is not followed now" in line.inner_text(), "the closed page")
        assert "Run history in the main window has the job." in line.inner_text()
        read = len(_studio_calls(page, "viewer_studio_jobs"))
        page.wait_for_timeout(1200)
        assert len(_studio_calls(page, "viewer_studio_jobs")) == read, "the page polls nothing"
        _studio_notes(page, {"planned": None, "jobs": [{**job, "state": "completed"}]})
        session.wait_for(lambda: "Choose Open predictions" in line.inner_text(), "the end")
        assert (news.text_content() or "").endswith("Faulted job 4242: finished.")
        assert page.evaluate("() => window.__STUDIO_TEST__.told") > 0
        press("Show the job page")
        session.wait_for(
            lambda: _studio_calls(page, "viewer_studio_job")[-1] == {"request": None}, "the page"
        )

        # The library's run with these faults, never the partial one with others.
        found = f"Run {STUDIO_FAULTED} (studio 1.0) has exactly these faults. It had no repair."
        assert found in block.inner_text()
        assert STUDIO_STOPPED not in block.inner_text()
        # The repaired run is newer: it comes second, says so, and has its own button.
        text = block.inner_text()
        fixed = f"Run {STUDIO_REPAIRED} (studio 1.0) has exactly these faults. Its poses were"
        assert text.index(found) < text.index(f"{fixed} repaired with bev-grid-search 1"), text
        serious = cast(list[dict[str, Any]], _serious_axe(page, ".fault-body"))
        assert serious == [], [(v["id"], [n["target"] for n in v["nodes"]]) for v in serious]
        run = page.locator("#prediction-run")
        other = page.locator("#prediction-compare")
        for kind, shown in (("repaired", STUDIO_REPAIRED), ("faulted", STUDIO_FAULTED)):
            press(f"Show the {kind} run beside the clean run")
            session.wait_for(lambda: run.inner_text().strip() == STUDIO_CLEAN, "the clean run")
            session.wait_for(lambda shown=shown: other.inner_text().strip() == f"B: {shown}", shown)
        comparing = page.get_by_role("switch", name="Show model comparison")
        assert comparing.get_attribute("aria-checked") == "true"

        # Another seed is another spec: no result, and the job says so and gives its faults back.
        seed = page.get_by_label("Seed (a whole number ≥ 0)")
        _preview_after(session, lambda: seed.fill("5"), '"seed":5')
        changed = "It is not for what is on screen: its faults differ."
        session.wait_for(lambda: changed in line.inner_text(), "the change")
        assert "No finished, scored run on this scene has exactly these faults" in (
            block.inner_text()
        )
        _preview_after(session, lambda: press("Load the faults of job 4242"), '"seed":0')
        session.wait_for(lambda: found in block.inner_text(), "the run again")
        assert (offset.input_value(), seed.input_value()) == ("1", "0")
        # The button has done its work and is gone; the focus is on the job's line, not lost.
        assert page.get_by_role("button", name="Load the faults of job 4242").count() == 0
        assert line.evaluate("node => node === document.activeElement")

        _preview_after(session, lambda: offset.fill("3"), '"pose_offset_x":3')
        stopped = f"Run {STUDIO_STOPPED} has these faults but is not shown as their result"
        session.wait_for(lambda: stopped in block.inner_text(), "the partial run")
        page.evaluate("() => { window.__STUDIO_TEST__.refuse = 'No job was set up: a reason.'; }")
        press("Set up a job for these faults…")
        session.wait_for(lambda: "No job was set up: a reason." in block.inner_text(), "refused")
        assert session.errors == [], session.errors
    finally:
        page.close()


def test_the_fault_studio_hands_a_sweep_over_and_says_which_faults_cannot_be_one(
    browser: Browser, studio_url: str
) -> None:
    """In the app's viewer window, from the keyboard: the faults on screen go to Sweeps as they
    are, in a request that says it is a sweep and never becomes a planned job; faults that no
    sweep can hold disable the button, and the note says what to change."""
    page = browser.new_page(viewport={"width": 1400, "height": 900})
    page.add_init_script(f"sessionStorage.setItem('coperceive-token', {json.dumps(STUDIO_TOKEN)});")
    page.add_init_script(STUDIO_DESKTOP_JS)
    session = _Session(page, studio_url)
    try:
        page.goto(f"{studio_url}/#/viewer", wait_until="networkidle")
        session.wait_status(f"{SCENE_STUDIO} at 0 µs")
        toggle = page.get_by_role("switch", name="Show fault studio")
        toggle.wait_for()
        _preview_after(session, toggle.click, "")
        block = page.get_by_role("group", name="Detections of these faults")
        button = page.get_by_role("button", name="Make this a sweep…", exact=True)
        assert button.is_disabled()
        assert "wait for its preview, to make a sweep." in block.inner_text()

        page.get_by_label("Agent to fault", exact=True).select_option("car-2")
        offset = page.get_by_label("Pose offset x (m, world x)")
        answer = _preview_after(session, lambda: offset.fill("1"), '"pose_offset_x":1')
        session.wait_for(button.is_enabled, "the sweep button")
        note = "with this scene, no model yet, the faults as one value each filled in."
        assert f"Opens Sweeps in the main window {note}" in block.inner_text()
        page.get_by_role("button", name="Set up a job for these faults…").focus()
        page.keyboard.press("Tab")
        assert button.evaluate("node => node === document.activeElement")
        page.keyboard.press("Enter")
        opened = "Sweeps is open in the main window."
        session.wait_for(lambda: opened in block.inner_text(), "the answer")
        request = {
            "scene_id": SCENE_STUDIO,
            "plugin": None,
            "model": None,
            "spec": answer["spec"],
            "repair": None,
            "sweep": True,
        }
        assert _studio_calls(page, "viewer_studio_job") == [{"request": request}]
        assert "Planned:" not in block.inner_text()
        serious = cast(list[dict[str, Any]], _serious_axe(page, ".fault-body"))
        assert serious == [], [(v["id"], [n["target"] for n in v["nodes"]]) for v in serious]

        _preview_after(session, lambda: offset.fill("0.0000000001"), '"pose_offset_x":1e-10')
        small = "car-2: Pose offset x (m, world x) is 1e-10: a sweep takes at most 9 digits"
        session.wait_for(lambda: small in block.inner_text(), "the number no sweep can hold")
        assert button.is_disabled()
        seed = page.get_by_label("Seed (a whole number ≥ 0)")
        _preview_after(session, lambda: offset.fill("1"), '"pose_offset_x":1')
        _preview_after(session, lambda: seed.fill("1000000000"), '"seed":1000000000')
        large = "The seed is 1000000000: a sweep takes a whole number of at most 9 digits."
        session.wait_for(lambda: large in block.inner_text(), "the seed no sweep can hold")
        assert button.is_disabled()
        _preview_after(session, lambda: seed.fill("0"), '"seed":0')
        session.wait_for(button.is_enabled, "the sweep button again")
        drop = page.get_by_label("Leave the agent out of every frame")
        _preview_after(session, drop.click, '"drop":true')
        left_out = "so it cannot leave an agent out: clear Leave the agent out for car-2"
        session.wait_for(lambda: left_out in block.inner_text(), "the agent left out")
        assert button.is_disabled()
        # A job can leave an agent out: only the sweep is refused.
        assert page.get_by_role("button", name="Set up a job for these faults…").is_enabled()
        assert len(_studio_calls(page, "viewer_studio_job")) == 1
        assert session.errors == [], session.errors
    finally:
        page.close()


def test_a_run_and_a_job_of_one_scene_are_never_shown_for_the_same_faults_on_another(
    browser: Browser, studio_url: str
) -> None:
    """A latency of every cooperating agent is the same spec on both scenes, and only the first
    one has a run and a job with it: the second scene names, compares and lists neither."""
    page = browser.new_page(viewport={"width": 1400, "height": 900})
    page.add_init_script(f"sessionStorage.setItem('coperceive-token', {json.dumps(STUDIO_TOKEN)});")
    page.add_init_script(STUDIO_DESKTOP_JS)
    session = _Session(page, studio_url)
    try:
        page.goto(f"{studio_url}/#/viewer", wait_until="networkidle")
        session.wait_status(f"{SCENE_STUDIO} at 0 µs")
        toggle = page.get_by_role("switch", name="Show fault studio")
        toggle.wait_for()
        _preview_after(session, toggle.click, "")
        block = page.get_by_role("group", name="Detections of these faults")
        latency = page.get_by_label("Latency (ms, ≥ 0)")
        answer = _preview_after(session, lambda: latency.fill("100"), "latency_ms")
        request = {
            "scene_id": SCENE_STUDIO,
            "plugin": "fake",
            "model": "default",
            "spec": answer["spec"],
            "repair": None,
        }
        job: dict[str, Any] = {
            "request": request,
            "repair_options": [],
            "job_id": "4242",
            "plan_id": STUDIO_LATE,
            "server_name": "Cluster A",
            "state": "completed",
            "queue_reason": None,
            "exit_code": 0,
            "read_at": int(time.time() * 1000),
            "followed": True,
        }
        _studio_notes(page, {"planned": {**request, "spec": None}, "jobs": [job]})
        found = f"Run {STUDIO_LATE} (studio 1.0) has exactly these faults."
        compare = block.get_by_role("button", name="Show the faulted run beside")

        def shown_here() -> bool:
            text = block.inner_text()
            return found in text and "Faulted job 4242" in text and "Planned: a clean job" in text

        session.wait_for(shown_here, "the first scene's run and job")
        assert compare.is_enabled()

        session.choose_scene(SCENE_STUDIO_B)
        session.wait_for(lambda: latency.input_value() == "", "the other scene's own fields")
        latency.fill("100")
        nothing = "No finished, scored run on this scene has exactly these faults"
        session.wait_for(lambda: nothing in block.inner_text(), "the other scene's answer")
        spec = page.locator("code.fault-spec")
        session.wait_for(lambda: spec.inner_text() == answer["spec"], "the same spec")
        page.wait_for_timeout(500)  # a late answer of the first scene would show by now
        text = block.inner_text()
        assert nothing in text and f"Run {STUDIO_LATE}" not in text, text
        assert "4242" not in text and "Planned:" not in text, text
        assert compare.count() == 0

        page.locator("#scene-id").click()
        page.get_by_role("option", name=SCENE_STUDIO, exact=True).click()
        session.wait_status(f"{SCENE_STUDIO} at")
        session.wait_for(shown_here, "the first scene's run and job again")
        assert session.errors == [], session.errors
    finally:
        page.close()


def test_the_fault_studio_without_the_app_shows_the_command_and_no_job_button(
    browser: Browser, studio_url: str
) -> None:
    session = _studio(browser, studio_url, setting=True)
    page = session.page
    try:
        _preview_after(session, page.get_by_role("switch", name="Show fault studio").click, "")
        page.get_by_label("Agent to fault", exact=True).select_option("car-2")
        offset = page.get_by_label("Pose offset x (m, world x)")
        answer = _preview_after(session, lambda: offset.fill("1"), '"pose_offset_x":1')
        block = page.get_by_role("group", name="Detections of these faults")
        page.get_by_text("The same run as a command", exact=True).click()
        shown = block.locator("code.fault-command")
        session.wait_for(lambda: shown.count() == 1, "the command")
        assert shlex.split(shown.inner_text()) == [
            "coperceive",
            "model",
            "run",
            "PLUGIN",
            "--model=MODEL",
            "--scenes=SCENES_FOLDER",
            f"--scene-ids={SCENE_STUDIO}",
            "--out=RUNS_FOLDER",
            "--run-id=RUN_ID",
            "--option=checkpoint=CHECKPOINT_FILE",
            f"--perturb={answer['spec']}",
            "--evaluate",
        ]
        assert "This page cannot set up a job or a sweep" in block.inner_text()
        assert block.get_by_role("button", name="Set up").count() == 0
        assert block.get_by_role("button", name="Make this a sweep").count() == 0
        # The run is in the served library, so the compare works here too.
        assert block.get_by_role("button", name="Show the faulted run beside").is_enabled()
        assert session.errors == [], session.errors
    finally:
        page.close()


def test_edit_boxes_and_the_fault_studio_each_need_their_setting_and_work_side_by_side(
    browser: Browser, studio_url: str
) -> None:
    """Each setting alone shows only its own card and asks only its own routes. With both on,
    a box moved through a patch is drawn and outlined at its new place while the studio's sent
    sweeps stay as they were and are not asked for again; a fault changed afterwards moves the
    sweeps and leaves the chosen box and its outline alone."""
    studio_only = _studio(browser, studio_url, setting=True)
    try:
        assert studio_only.page.locator("summary", has_text="Fault studio").count() == 1
        assert _edit_card(studio_only).count() == 0
        assert not any("/patches" in url for url in studio_only.requests), studio_only.requests
    finally:
        studio_only.page.close()
    editing_only = _studio(browser, studio_url, setting=False, editing=True)
    try:
        assert _edit_card(editing_only).count() == 1
        assert editing_only.page.locator("summary", has_text="Fault studio").count() == 0
        assert not any("fault-" in url for url in editing_only.requests), editing_only.requests
    finally:
        editing_only.page.close()

    session = _studio(browser, studio_url, setting=True, editing=True)
    page = session.page
    try:

        def outline() -> list[Any]:
            script = """() => {
                const mesh = window.__COPERCEIVE_STAGE__.highlight;
                return [mesh.visible, mesh.position.x, mesh.position.y];
            }"""
            return cast(list[Any], page.evaluate(script))

        def drawn(expected: list[float]) -> bool:
            shown = _overlay(session)
            got = shown["parts"].get("points", [])
            return (
                shown["visible"]
                and len(got) == len(expected)
                and all(abs(a - b) <= 1e-4 for a, b in zip(got, expected, strict=True))
            )

        def previews() -> int:
            return sum("/fault-preview" in url for url in session.requests)

        _preview_after(session, page.get_by_role("switch", name="Show fault studio").click, "")
        page.get_by_label("Agent to fault", exact=True).select_option("car-2")
        offset = page.get_by_label("Pose offset x (m, world x)")
        answer = _preview_after(session, lambda: offset.fill("1.5"), '"pose_offset_x":1.5')
        sent = _sent_points(session, answer, ego=False)
        session.wait_for(lambda: drawn(sent), "the sent sweeps")
        asked = previews()

        _press(session, "Show")
        _edit_card(session).get_by_label("New patch id").fill("beside-faults")
        _press(session, "Start a patch")
        _choose_box(session, "car a ")
        session.wait_for(lambda: outline() == [True, 15, 0], "the chosen box outlined")
        cx = _field(session, "Selected box", "cx")
        cx.fill("16")
        cx.press("Enter")
        session.wait_for(lambda: outline() == [True, 16, 0], "the moved box outlined")
        # Longer than the panel's wait after a change: a preview asked for again would show here.
        page.wait_for_timeout(600)
        assert drawn(sent), "the sent sweeps stay drawn over the patched frame"
        assert previews() == asked, session.requests

        again = _preview_after(session, lambda: offset.fill("2.5"), '"pose_offset_x":2.5')
        moved = _sent_points(session, again, ego=False)
        assert moved != sent
        session.wait_for(lambda: drawn(moved), "the sweeps under the changed fault")
        assert outline() == [True, 16, 0]
        assert _chosen_box(session).startswith("car a ")
        assert _history(session)[0].startswith("Edit e1: moved the box of row ")
        assert session.errors == [], session.errors
    finally:
        page.close()


def test_the_paper_panel_packs_capsules_when_asked_and_says_which_runs_have_none(
    browser: Browser, capsule_viewer: _CapsuleViewer
) -> None:
    """Off by default. Ticked, the export says the run has no capsule and shows the command;
    a refused address is an error at its own field, in the server's words, and goes away when
    the field is changed; and once the card is written the export says it is in the zip."""
    page = browser.new_page(viewport={"width": 1400, "height": 900})
    session = _Session(page, capsule_viewer.url)
    try:
        session.open()
        run = page.locator("#prediction-run")
        session.wait_for(lambda: run.count() == 1, "the run menu")
        _choose_run(page, session, PLAIN_RUN)
        page.click(".top-actions button:has-text('Export')")
        page.wait_for_selector("div[role='dialog'] h2:has-text('Export')", timeout=5000)
        report = page.locator("#paper-capsule-report")
        problem = page.locator("#paper-capsule-problem")
        address = page.locator("#paper-capsule-address")

        def export() -> dict[str, Any]:
            with page.expect_request(
                lambda request: request.method == "POST" and request.url.endswith("/export/paper")
            ) as sent:
                page.click("#export-paper")
            assert sent.value.response() is not None
            enabled = page.locator("#export-paper")
            session.wait_for(lambda: enabled.is_enabled(), "the export to finish")
            return cast(dict[str, Any], sent.value.post_data_json)

        def no_serious_problem_in_either_theme() -> None:
            for theme in ("light", "dark"):
                page.emulate_media(color_scheme=theme)
                page.wait_for_function(f"document.documentElement.dataset.theme === '{theme}'")
                assert _serious_axe(page, ".paper-export") == [], theme

        assert not page.locator("#paper-capsules").is_checked()
        assert address.count() == 0
        assert "capsules" not in export()
        # The region is there before it has anything to say, so its text is announced.
        assert report.get_attribute("role") == "status"
        assert report.inner_text() == ""

        page.locator("#paper-capsules").focus()
        page.keyboard.press("Space")
        session.wait_for(lambda: address.count() == 1, "the address field")
        asked = export()
        assert asked["capsules"] is True and "capsule_base_url" not in asked
        session.wait_for(lambda: report.inner_text() != "", "the capsule report")
        said = report.inner_text()
        assert "Capsules: 0 runs with a capsule in the zip, 1 run without one." in said, said
        assert f"coperceive repro export {PLAIN_RUN} --root SCENES" in said, said
        no_serious_problem_in_either_theme()

        address.fill("https://someone:hunter2@example.org")
        export()
        session.wait_for(lambda: problem.count() == 1, "the problem beside the field")
        assert "holds an account name or a password" in problem.inner_text()
        assert address.get_attribute("aria-invalid") == "true"
        assert "paper-capsule-problem" in (address.get_attribute("aria-describedby") or "")
        assert report.inner_text() == ""
        no_serious_problem_in_either_theme()
        address.fill("https://example.org/paper")
        session.wait_for(lambda: problem.count() == 0, "the problem to go away")

        card = export_card(
            ExportRequest(
                run_id=PLAIN_RUN,
                scenes_root=capsule_viewer.scenes,
                predictions_root=capsule_viewer.predictions,
                created_utc="2026-12-01T00:00:00Z",
            )
        )
        written = capsule_viewer.predictions / PLAIN_RUN / "capsule.json"
        written.write_text(card_text(card), encoding="utf-8")
        assert export()["capsule_base_url"] == "https://example.org/paper"
        session.wait_for(lambda: report.inner_text() != "", "the second report")
        assert report.inner_text().strip() == (
            "Capsules: 1 run with a capsule in the zip, 0 runs without one."
        )
        saved = capsule_viewer.scenes / "exports" / f"{SCENE_FULL}-paper.zip"
        with zipfile.ZipFile(saved) as archive:
            assert archive.read(f"capsules/run-{PLAIN_RUN}.json") == written.read_bytes()
        assert session.errors == [], session.errors
    finally:
        page.close()


@pytest.fixture(scope="module")
def demo_viewer_url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """The synthetic demo scene with its evaluated run, as `coperceive demo create` writes it."""
    bundle = _bundle_dir()
    if bundle is None:
        _unavailable("no web bundle: set COPERCEIVE_WEB_DIST to a vite build directory")
    demo = create_demo(tmp_path_factory.mktemp("demo-viewer"))
    app = create_app(root=demo.scenes, token=None, predictions=demo.predictions, static=bundle)
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, name="viewer-demo-e2e", daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started, "uvicorn did not start"
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)


@pytest.fixture
def demo_session(browser: Browser, demo_viewer_url: str) -> Iterator[_Session]:
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    try:
        session = _Session(page, demo_viewer_url)
        page.goto(f"{demo_viewer_url}/#/viewer", wait_until="networkidle")
        session.wait_status(DEMO_SCENE)
        session.wait_for(lambda: page.locator(".spark-eval").count() == 2, "the run's curves")
        yield session
        assert session.errors == [], session.errors
    finally:
        page.close()


def _use_theme(page: Page, theme: Literal["dark", "light"]) -> None:
    page.emulate_media(color_scheme=theme)
    page.wait_for_function(f"document.documentElement.dataset.theme === '{theme}'")


# Each group of options: its name, its ground, the chosen option's fill and text, and the text
# of another option. The other options have no fill of their own, so they stand on the ground.
_SEGMENTS_JS = """() => [...document.querySelectorAll('.seg')].map((group) => {
    const chosen = group.querySelectorAll('[aria-pressed="true"], [aria-checked="true"]');
    const other = [...group.children].find((option) => option !== chosen[0]);
    const look = (node) => getComputedStyle(node);
    return {
        name: group.getAttribute('aria-label'),
        chosen: chosen.length,
        ground: look(group).backgroundColor,
        fill: look(chosen[0]).backgroundColor,
        text: look(chosen[0]).color,
        otherFill: look(other).backgroundColor,
        otherText: look(other).color,
    };
})"""

# The other controls and the empty card that stand on the same ground as the groups.
_ON_THE_GROUND_JS = """() => [
    ['the Run menu', document.querySelector('.viewer .menu-button')],
    ['Loop', document.querySelector('.viewer .loop-btn')],
    ['No object selected', document.querySelector('.viewer .side-card .panel-state-title')],
].map(([name, node]) => {
    let ground = node;
    while (getComputedStyle(ground).backgroundColor === 'rgba(0, 0, 0, 0)')
        ground = ground.parentElement;
    return [name, getComputedStyle(node).color, getComputedStyle(ground).backgroundColor];
})"""


def test_the_selected_option_stands_out_in_both_themes_and_every_viewer_style(
    demo_session: _Session, shots: Path
) -> None:
    """Colour by, Boxes, Speed and the camera strip's All | Agent: the chosen option differs
    from its group by 3:1 or more and every option's text is 4.5:1 or more on what is behind
    it, in the light and the dark theme and in the viewer styles that are dark in both. So is
    the text of the Run menu, Loop and the empty card of the selected object."""
    page = demo_session.page
    page.get_by_role("group", name="Boxes", exact=True).scroll_into_view_if_needed()
    # The strip comes with the camera frame, which is an answer of its own.
    strip = page.locator(".cam-strip").get_by_role("radiogroup", name="Camera strip")
    strip.wait_for(timeout=10000)
    seen: list[tuple[str, dict[str, Any]]] = []
    problems: list[str] = []
    for style in ("classic", "studio", "instrument", "cinema"):
        page.evaluate(
            "(style) => window.dispatchEvent(new CustomEvent('coperceive-viewer-style',"
            " { detail: { viewer_style: style } }))",
            style,
        )
        page.wait_for_function(
            "(style) => document.querySelector('.viewer').dataset.viewerStyle === style",
            arg=style,
        )
        for theme in ("dark", "light"):
            _use_theme(page, theme)
            groups = cast(list[dict[str, Any]], page.evaluate(_SEGMENTS_JS))
            seen += [(f"{style} {theme} {group['name']}", group) for group in groups]
            for name, text, ground in cast(list[list[str]], page.evaluate(_ON_THE_GROUND_JS)):
                ratio = _contrast(text, ground)
                if ratio < 4.5:
                    problems.append(f"{style} {theme} {name}: {ratio:.2f}:1, 4.5:1 is needed")
            if style == "classic":
                page.screenshot(path=str(shots / f"selected-options-{theme}.png"))
            elif style == "studio" and theme == "light":
                page.screenshot(path=str(shots / "selected-options-studio-light.png"))

    names = {"Colour by", "Boxes", "Speed", "Camera strip"}
    assert names <= {str(group["name"]) for _, group in seen}, seen
    assert len(seen) >= 8 * len(names), seen
    for where, group in seen:
        assert group["chosen"] == 1, (where, group)
        assert group["otherFill"] == "rgba(0, 0, 0, 0)", (where, group)
        for what, least, front, back in (
            ("the selected option", 3.0, group["fill"], group["ground"]),
            ("its text", 4.5, group["text"], group["fill"]),
            ("another option's text", 4.5, group["otherText"], group["ground"]),
        ):
            ratio = _contrast(front, back)
            if ratio < least:
                problems.append(f"{where}: {what} is {ratio:.2f}:1, {least}:1 is needed")
    assert problems == [], "\n".join(problems)


def test_the_paper_checkboxes_stand_beside_their_labels(
    demo_session: _Session, shots: Path
) -> None:
    """Every checkbox of the Paper panel is on one line with its label: the box first, the
    text right after it at the same height, as it is written and not in capitals. Decimals and
    Web address are on one line too, the text first and the field right after it."""
    page = demo_session.page
    _open_export(page)
    page.check("#paper-qualitative")
    page.check("#paper-capsules")
    for theme in ("dark", "light"):
        _use_theme(page, theme)
        page.locator(".paper-export").screenshot(path=str(shots / f"paper-panel-{theme}.png"))

    rows = cast(
        list[dict[str, Any]],
        page.evaluate(
            """() => [...document.querySelectorAll('.paper-export input[type=checkbox],'
                + ' #paper-decimals, #paper-capsule-address')].map((input) => {
                const checkbox = input.type === 'checkbox';
                const label = input.closest('label');
                const text = [...label.childNodes].find((node) => node.nodeType === 3);
                const range = document.createRange();
                range.selectNode(text);
                const box = input.getBoundingClientRect();
                const words = range.getBoundingClientRect();
                return {
                    name: text.textContent,
                    checkbox,
                    width: box.width,
                    gap: checkbox ? words.left - box.right : box.left - words.right,
                    lower: (words.top + words.bottom) / 2 - (box.top + box.bottom) / 2,
                    capitals: getComputedStyle(label).textTransform,
                };
            })"""
        ),
    )
    names = {row["name"] for row in rows}
    assert {"Object counts", "Qualitative frames", "Reproducibility capsules"} <= names, rows
    assert {"Decimals", "Web address (optional)"} <= names, rows
    wrong = [
        row
        for row in rows
        if (row["checkbox"] and row["width"] > 20)
        or not 0 <= row["gap"] <= 12
        or abs(row["lower"]) > 3
        or row["capitals"] != "none"
    ]
    assert wrong == [], wrong


def test_the_curve_labels_do_not_cover_the_curves(demo_session: _Session, shots: Path) -> None:
    """The names "Precision · Recall" and "FP" stand left of their curves, clear of "boxes in
    range" and of each other, and the curves are as wide as the slider, so a sample is at one
    place in both."""
    page = demo_session.page
    for theme in ("dark", "light"):
        _use_theme(page, theme)
        page.locator(".timeline").screenshot(path=str(shots / f"timeline-{theme}.png"))

    found = cast(
        dict[str, Any],
        page.evaluate(
            """() => {
                const edges = (node) => {
                    const box = node.getBoundingClientRect();
                    return [box.left, box.top, box.right, box.bottom];
                };
                const labels = [...document.querySelectorAll('.spark-eval span')];
                return {
                    timeline: edges(document.querySelector('.timeline')),
                    track: edges(document.querySelector('.timeline .track')),
                    curves: [...document.querySelectorAll('.spark-eval svg')].map(edges),
                    labels: [document.querySelector('.hist-label'), ...labels].map((node) => ({
                        text: node.textContent,
                        edges: edges(node),
                        cut: node.scrollWidth > node.clientWidth,
                    })),
                };
            }"""
        ),
    )

    def meet(a: list[float], b: list[float]) -> bool:
        return min(a[2], b[2]) - max(a[0], b[0]) > 0.5 and min(a[3], b[3]) - max(a[1], b[1]) > 0.5

    labels = cast(list[dict[str, Any]], found["labels"])
    assert [label["text"] for label in labels] == ["boxes in range", "Precision · Recall", "FP"]
    for index, label in enumerate(labels):
        for curve in found["curves"]:
            assert not meet(label["edges"], curve), (label, curve)
        for other in labels[index + 1 :]:
            assert not meet(label["edges"], other["edges"]), (label, other)
        assert not label["cut"], label
        assert label["edges"][0] >= found["timeline"][0], (label, found["timeline"])
        assert label["edges"][3] <= found["timeline"][3], (label, found["timeline"])
    for curve in found["curves"]:
        assert curve[0] == pytest.approx(found["track"][0], abs=0.5), found
        assert curve[2] == pytest.approx(found["track"][2], abs=0.5), found


def _library_scene(number: int) -> dict[str, object]:
    """One made-up scene as the desktop library lists it."""
    scene_id = f"demo_crossing_{number:05d}"
    agents = [
        {"agent_id": f"car_{index}", "agent_type": "vehicle", "cameras": 4, "lidars": 1}
        for index in range(1, 2 + number)
    ]
    return {
        "scene_id": scene_id,
        "path": f"/scenes/{scene_id}",
        "dataset": "Example dataset",
        "town": "Example town",
        "duration_s": 8.0 + 2 * number,
        "sample_count": 80 + 20 * number,
        "rate_hz": 10.0,
        "agent_count": len(agents),
        "agents": agents,
        "sensor_modalities": ["camera", "lidar"],
        "size_bytes": 120_000_000 * number,
        "has_images": "full",
        "has_thumbnail": False,
        "has_map": True,
        "is_complete": True,
        "is_valid": True,
    }


def test_the_library_keeps_check_and_open_in_view_in_a_1280_pixel_window(
    browser: Browser, demo_viewer_url: str, shots: Path
) -> None:
    """At 1280x800 the Library leaves out Modalities and Agents, which the panel beside it
    shows, so the table fits and Check and Open are in view without scrolling sideways. In a
    1600 px window every column is there."""
    page = browser.new_page(viewport={"width": 1280, "height": 800})
    session = _Session(page, demo_viewer_url)
    # Get Data, a hidden tab of the same page, has a table and a panel too.
    grid = page.get_by_role("grid", name="Library scenes")
    headers = grid.locator("[role=columnheader]")
    try:
        page.goto(f"{demo_viewer_url}/#/connect", wait_until="networkidle")
        page.get_by_role("button", name=f"Open scene {DEMO_SCENE}").wait_for(timeout=10000)
        page.evaluate(
            "(scenes) => window.dispatchEvent("
            "new CustomEvent('coperceive-test-library-seed', { detail: { scenes } }))",
            [_library_scene(number) for number in (1, 2, 3, 4)],
        )
        panel = page.get_by_role("complementary", name="Selected scene")
        panel.get_by_text("demo_crossing_00001").wait_for(timeout=10000)
        for theme in ("dark", "light"):
            _use_theme(page, theme)
            page.screenshot(path=str(shots / f"library-1280x800-{theme}.png"))

        needed, room = grid.evaluate(
            "(grid) => [grid.parentElement.scrollWidth, grid.parentElement.clientWidth]"
        )
        assert needed <= room, f"the table needs {needed} px and has {room} px"
        narrow = ["Scene", "Dataset · town", "Duration", "Size", "Check", ""]
        assert headers.all_text_contents() == narrow
        beside = panel.bounding_box()
        assert beside is not None
        opens = page.get_by_role("button", name=re.compile("^Open scene "))
        assert opens.count() == 4
        for index in range(opens.count()):
            box = opens.nth(index).bounding_box()
            assert box is not None and box["x"] + box["width"] <= beside["x"], (box, beside)
        # What the table leaves out is in the panel.
        told = panel.inner_text()
        assert "2 agents" in told.lower(), told
        assert "4 cam · 1 LiDAR" in told, told

        page.set_viewport_size({"width": 1600, "height": 1000})
        headers.nth(7).wait_for(state="attached", timeout=10000)
        assert headers.all_text_contents() == [
            "Scene",
            "Dataset · town",
            "Duration",
            "Agents",
            "Modalities",
            "Size",
            "Check",
            "",
        ]
        assert session.errors == [], session.errors
    finally:
        page.close()
