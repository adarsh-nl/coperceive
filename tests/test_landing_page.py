# SPDX-License-Identifier: Apache-2.0
"""Browser checks for the public landing page."""

from __future__ import annotations

import functools
import http.server
import importlib.util
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Literal, NoReturn, cast

import pytest

try:
    from playwright.sync_api import (
        Browser,
        ConsoleMessage,
        Page,
        Playwright,
        Request,
        Response,
        Route,
        sync_playwright,
    )
    from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
except ImportError:
    if os.environ.get("COPERCEIVE_E2E_REQUIRED", "") not in {"", "0"}:
        raise
    pytest.skip("playwright is not installed", allow_module_level=True)

ROOT = Path(__file__).resolve().parent.parent
DIST_DIR = ROOT / "site" / "dist"
AXE_PATH = ROOT / "site" / "node_modules" / "axe-core" / "axe.min.js"
PREFIX = "/coperceive"

REQUIRED = os.environ.get("COPERCEIVE_E2E_REQUIRED", "") not in {"", "0"}

CHROME_ARGS = [
    "--no-sandbox",
    "--disable-dev-shm-usage",
    "--use-gl=angle",
    "--use-angle=swiftshader",
    "--enable-unsafe-swiftshader",
    "--ignore-gpu-blocklist",
    # The landing canvases are 2D. On SwiftShader (software GL) an accelerated 2D canvas
    # is slow enough that screenshots never get a frame; raster them on the CPU instead.
    "--disable-accelerated-2d-canvas",
]


def _unavailable(reason: str) -> NoReturn:
    if REQUIRED:
        pytest.fail(reason)
    pytest.skip(reason)


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture(scope="module")
def site_server(tmp_path_factory: pytest.TempPathFactory):
    if not (DIST_DIR / "index.html").is_file():
        _unavailable(f"site/dist missing at {DIST_DIR}. Run npm run build in site/.")
    root = tmp_path_factory.mktemp("pages-root")
    (root / "coperceive").symlink_to(DIST_DIR, target_is_directory=True)
    port = find_free_port()
    handler = functools.partial(QuietHandler, directory=str(root))
    httpd = http.server.HTTPServer(("127.0.0.1", port), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    time.sleep(0.2)
    yield f"http://127.0.0.1:{port}{PREFIX}/"
    httpd.shutdown()


def _launch(playwright: Playwright) -> Browser:
    try:
        return playwright.chromium.launch(args=CHROME_ARGS)
    except Exception:
        chrome = os.environ.get("CHROME_PATH", "/usr/local/bin/google-chrome")
        try:
            return playwright.chromium.launch(executable_path=chrome, args=CHROME_ARGS)
        except Exception as exc:
            _unavailable(f"Failed to launch chromium: {exc}")


_CANVAS_JS = """(selector) => {
    const canvas = document.querySelector(selector);
    if (!canvas || canvas.width < 2 || canvas.height < 2) return null;
    const probe = document.createElement('canvas');
    probe.width = canvas.width;
    probe.height = canvas.height;
    const ctx = probe.getContext('2d');
    if (!ctx) return null;
    ctx.drawImage(canvas, 0, 0);
    return ctx.getImageData(0, 0, probe.width, probe.height).data;
}"""


def _with_pixels(body: str) -> str:
    return "(selector) => {\n  const data = (" + _CANVAS_JS + ")(selector);\n" + body + "\n}"


def _as_int(value: object, selector: str) -> int:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    raise AssertionError(f"{selector} did not return an int")


def _pixel_count(page: Page, selector: str) -> int:
    script = _with_pixels(
        """
            if (!data) return -1;
            let n = 0;
            for (let i = 0; i < data.length; i += 16) {
                if (data[i] + data[i + 1] + data[i + 2] > 18) n += 1;
            }
            return n;
        """
    )
    return _as_int(page.evaluate(script, selector), selector)


def _hash(page: Page, selector: str) -> int:
    script = _with_pixels(
        """
            if (!data) return 0;
            let h = 2166136261;
            for (let i = 0; i < data.length; i += 64) {
                h ^= data[i] + data[i + 1] * 3 + data[i + 2] * 7;
                h = Math.imul(h, 16777619);
            }
            return h >>> 0;
        """
    )
    return _as_int(page.evaluate(script, selector), selector)


REPO = "https://github.com/adarsh-nl/coperceive"
LATEST_RELEASE_URL = "https://api.github.com/repos/adarsh-nl/coperceive/releases/latest"
_STUB_LATEST_RELEASE = {
    "tag_name": "v0.1.1",
    "assets": [
        {
            "name": "Coperceive_0.1.1_aarch64.dmg",
            "browser_download_url": "https://example.test/Coperceive_0.1.1_aarch64.dmg",
        }
    ],
}


def _stub_latest_release(page: Page) -> None:
    def _fulfill(route: Route) -> None:
        route.fulfill(
            status=200,
            content_type="application/json",
            headers={"access-control-allow-origin": "*"},
            body=json.dumps(_STUB_LATEST_RELEASE),
        )

    page.route(LATEST_RELEASE_URL, _fulfill)


INSTALL = (
    '$ pip install -e ".[app,griffin]"\n'
    "$ coperceive convert griffin --subset 25m --raw-root ./griffin-release --out ./scenes\n"
    "$ coperceive serve --root ./scenes\n"
    "→ http://127.0.0.1:8731"
)


SHOTS = os.environ.get("COPERCEIVE_E2E_SHOTS", "")


def _shot(page: Page, tmp_path: Path, name: str) -> None:
    """Viewport screenshot to tmp_path, and to COPERCEIVE_E2E_SHOTS when that is set."""
    page.screenshot(path=str(tmp_path / f"{name}.png"), full_page=False)
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(SHOTS) / f"{name}.png"), full_page=False)


STATS_HAS = "(t) => document.querySelector('[data-eval-stats]').textContent.includes(t)"


def _axe_serious(page: Page) -> list[tuple[object, object]]:
    assert AXE_PATH.is_file()
    page.evaluate(AXE_PATH.read_text())
    report = cast(
        dict[str, object],
        page.evaluate(
            """() => axe.run({
                runOnly: { type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'] }
            })"""
        ),
    )
    violations_obj = report.get("violations", [])
    if not isinstance(violations_obj, list):
        raise AssertionError("axe violations missing")
    serious: list[tuple[object, object]] = []
    for item in cast(list[object], violations_obj):
        if isinstance(item, dict):
            row = cast(dict[str, object], item)
            if row.get("impact") in {"serious", "critical"}:
                serious.append((row.get("id"), row.get("impact")))
    return serious


def _scroll_story(page: Page, step: float) -> None:
    """Scroll so the pinned story's progress is ``step`` of 5 (0 = hero, 4.5 = last caption)."""
    page.evaluate(
        """(step) => {
            const el = document.querySelector('[data-screen-label=Story]');
            const span = el.offsetHeight - window.innerHeight;
            window.scrollTo(0, el.offsetTop + span * step / 5);
        }""",
        step,
    )
    page.wait_for_timeout(250)


def _opacity(page: Page, selector: str) -> float:
    value = page.evaluate(
        "(s) => Number(getComputedStyle(document.querySelector(s)).opacity)", selector
    )
    assert isinstance(value, (int, float))
    return float(value)


_STORY_STATE = """() => {
    const story = document.querySelector('[data-screen-label=Story]');
    const rect = story.getBoundingClientRect();
    return {
        scrollY: window.scrollY,
        storyTop: story.offsetTop,
        storyHeight: story.offsetHeight,
        innerHeight: window.innerHeight,
        progress: 5 * Math.min(1, Math.max(0,
            -rect.top / Math.max(1, rect.height - window.innerHeight))),
        captions: [...document.querySelectorAll('[data-step]')].map((el) => el.style.opacity),
        bar: document.querySelector('[data-progress]').style.height,
    };
}"""


def _wait_story_step(page: Page, shown: str, hidden: str) -> None:
    """Wait until the story's animation loop has applied the scroll: ``shown`` fully
    visible and ``hidden`` gone. The captions are set by the canvas's per-frame
    tick, not by a CSS transition, so a fixed sleep can read them before any frame
    has run since the scroll (seen on CI's software-rendered runner)."""
    condition = """([shown, hidden]) => {
        const opacity = (s) => Number(getComputedStyle(document.querySelector(s)).opacity);
        return opacity(shown) > 0.9 && opacity(hidden) < 0.1;
    }"""
    try:
        page.wait_for_function(condition, arg=[shown, hidden], timeout=15000)
    except PlaywrightTimeoutError:
        frames = page.evaluate(
            "() => new Promise((done) => { let n = 0; const end = performance.now() + 1000;"
            " const f = () => { n++;"
            " performance.now() < end ? requestAnimationFrame(f) : done(n); };"
            " requestAnimationFrame(f); })"
        )
        state = page.evaluate(_STORY_STATE)
        raise AssertionError(
            f"the story never showed {shown} and hid {hidden}: {state}; {frames} frames in 1 s"
        ) from None


def _wait_canvas_drawn(page: Page, selector: str) -> None:
    """Wait for the story scene (a lazily loaded chunk) to draw its first frames."""
    deadline = time.monotonic() + 15
    while _pixel_count(page, selector) <= 20:
        assert time.monotonic() < deadline, f"{selector} drew nothing in 15 s"
        page.wait_for_timeout(100)


def _wait_canvas_moved(page: Page, selector: str, before: int) -> None:
    """Wait for ``selector`` to draw a frame that differs from the one hashed as ``before``.
    A fixed sleep can read the same frame twice when CI's software-rendered runner
    hasn't ticked the animation in time."""
    deadline = time.monotonic() + 5
    while _hash(page, selector) == before:
        assert time.monotonic() < deadline, f"{selector} did not change in 5 s (hash {before})"
        page.wait_for_timeout(100)


def _assert_simulated_badge(page: Page, container_selector: str) -> None:
    badge = page.locator(f"{container_selector} [data-simulated-badge]")
    assert badge.count() == 1
    assert badge.is_visible()
    assert badge.inner_text().strip() == "Simulated"


def _assert_badge_avoids_controls(page: Page, container_selector: str) -> None:
    badge_box = page.locator(f"{container_selector} [data-simulated-badge]").bounding_box()
    assert badge_box is not None
    controls = page.locator(f"{container_selector} [role='group']")
    for idx in range(controls.count()):
        ctrl_box = controls.nth(idx).bounding_box()
        assert ctrl_box is not None
        overlaps = not (
            badge_box["x"] + badge_box["width"] <= ctrl_box["x"]
            or ctrl_box["x"] + ctrl_box["width"] <= badge_box["x"]
            or badge_box["y"] + badge_box["height"] <= ctrl_box["y"]
            or ctrl_box["y"] + ctrl_box["height"] <= badge_box["y"]
        )
        assert not overlaps, f"Badge {badge_box} overlaps control {ctrl_box}"


def test_landing_motion_story_sections_and_axe(site_server: str, tmp_path: Path):
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        _stub_latest_release(page)
        errors: list[str] = []
        requests: list[str] = []

        def on_error(err: BaseException) -> None:
            errors.append(str(err))

        def on_console(msg: ConsoleMessage) -> None:
            if msg.type == "error":
                errors.append(msg.text)

        page.on("pageerror", on_error)
        page.on("console", on_console)
        page.on("request", lambda req: requests.append(req.url))

        response = page.goto(site_server, wait_until="networkidle")
        assert response is not None and response.status == 200
        # Fonts and scripts are self-hosted. The one off-origin request is the
        # latest-release lookup, so a published release replaces the build-time copy.
        origin = site_server.split("/coperceive/")[0]
        latest = LATEST_RELEASE_URL
        deadline = time.monotonic() + 5
        while latest not in requests and time.monotonic() < deadline:
            page.wait_for_timeout(100)
        off_origin = [url for url in requests if not url.startswith(origin)]
        assert off_origin == [latest]

        assert page.locator("h1").inner_text() == "Many agents.\nOne scene."
        nav = page.locator("header nav a")
        assert nav.all_inner_texts() == ["Pipeline", "Install", "Docs", "GitHub"]
        assert nav.nth(2).get_attribute("href") == "/coperceive/docs/"
        assert nav.nth(3).get_attribute("href") == REPO
        assert page.get_by_role("link", name="View on GitHub").get_attribute("href") == REPO
        docs = page.get_by_role("link", name="Read the docs").get_attribute("href")
        assert docs == f"{REPO}/tree/main/docs"

        # The story canvas draws and moves.
        page.wait_for_selector("canvas[data-bev=hero]", timeout=15000)
        _wait_canvas_drawn(page, "canvas[data-bev=hero]")
        assert _pixel_count(page, "canvas[data-bev=hero]") > 20
        hero_label = page.locator("canvas[data-bev=hero]").get_attribute("aria-label") or ""
        assert hero_label.startswith("A simulated city block")
        _assert_simulated_badge(page, "[data-screen-label='Story']")
        hero_a = _hash(page, "canvas[data-bev=hero]")
        _wait_canvas_moved(page, "canvas[data-bev=hero]", hero_a)
        assert hero_a != _hash(page, "canvas[data-bev=hero]")
        _shot(page, tmp_path, "landing-1440-hero")

        # Scrolling the pinned story swaps the captions and fills the progress bar.
        _scroll_story(page, 2.5)
        _wait_story_step(page, "[data-step='2']", "[data-step='1']")
        assert _opacity(page, "[data-step='2']") > 0.9
        assert _opacity(page, "[data-step='1']") < 0.1
        assert page.locator("[data-step='2']").get_attribute("aria-hidden") == "false"
        bar = page.evaluate(
            "() => parseFloat(document.querySelector('[data-progress]').style.height)"
        )
        assert isinstance(bar, (int, float)) and 40 < float(bar) < 60
        _shot(page, tmp_path, "landing-1440-story-2")
        _scroll_story(page, 4.6)
        page.wait_for_timeout(1500)
        _shot(page, tmp_path, "landing-1440-story-4")

        # Pipeline cards and the install block, which types itself out.
        assert page.locator("#pipeline h3").all_inner_texts() == [
            "Any dataset, one manifest",
            "Check before you train",
            "Every agent in 3D",
            "Score in the world frame",
        ]
        page.locator("#pipeline").scroll_into_view_if_needed()
        page.wait_for_timeout(1200)
        _shot(page, tmp_path, "landing-1440-pipeline")
        page.locator("#install").scroll_into_view_if_needed()
        # It starts holding the full text; typing begins once it is in view.
        page.wait_for_function(
            "() => document.querySelector('[data-term]').textContent.endsWith('▍')", timeout=10000
        )
        page.wait_for_function(
            "(t) => document.querySelector('[data-term]').textContent === t",
            arg=INSTALL,
            timeout=10000,
        )
        _shot(page, tmp_path, "landing-1440-install")

        # The evaluate demo answers its toggles.
        page.locator("#evaluate").scroll_into_view_if_needed()
        page.wait_for_function(
            STATS_HAS,
            arg="det-v1 · IoU ≥ 0.5",
            timeout=10000,
        )
        page.get_by_role("button", name="IoU ≥ 0.7").click()
        page.get_by_role("button", name="det-v2").click()
        page.wait_for_function(
            STATS_HAS,
            arg="det-v2 · IoU ≥ 0.7",
            timeout=5000,
        )
        assert page.get_by_role("button", name="det-v2").get_attribute("aria-pressed") == "true"
        assert _pixel_count(page, "canvas[data-eval]") > 20
        eval_label = page.locator("canvas[data-eval]").get_attribute("aria-label") or ""
        assert eval_label.startswith("A simulated drive")
        _assert_simulated_badge(page, "#evaluate")
        _assert_badge_avoids_controls(page, "#evaluate")
        page.evaluate("() => window.scrollBy(0, window.innerHeight * 0.8)")
        page.wait_for_timeout(1500)
        _shot(page, tmp_path, "landing-1440-evaluate")

        for anchor in ("#pipeline", "#install"):
            assert page.locator(anchor).count() == 1

        # A fresh load: the skip link is the first tab stop.
        page.goto(site_server, wait_until="networkidle")
        page.keyboard.press("Tab")
        assert (
            page.evaluate("() => document.activeElement?.textContent?.trim()") == "Skip to content"
        )
        assert (
            page.evaluate("() => getComputedStyle(document.activeElement).outlineStyle") != "none"
        )

        assert _axe_serious(page) == []

        page.set_viewport_size({"width": 375, "height": 812})
        page.goto(site_server, wait_until="networkidle")
        page.wait_for_timeout(400)
        overflow = page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
        assert isinstance(overflow, (int, float)) and overflow <= 0
        page.wait_for_selector("canvas[data-bev=hero]", timeout=15000)
        page.wait_for_timeout(800)
        _assert_simulated_badge(page, "[data-screen-label='Story']")
        _shot(page, tmp_path, "landing-375-hero")
        page.locator("#evaluate").scroll_into_view_if_needed()
        page.evaluate("() => window.scrollBy(0, window.innerHeight * 0.8)")
        page.wait_for_selector("canvas[data-eval]", timeout=15000)
        _wait_canvas_drawn(page, "canvas[data-eval]")
        page.wait_for_timeout(800)
        _assert_simulated_badge(page, "#evaluate")
        _assert_badge_avoids_controls(page, "#evaluate")
        overflow_eval = page.evaluate(
            "() => document.documentElement.scrollWidth - window.innerWidth"
        )
        assert isinstance(overflow_eval, (int, float)) and overflow_eval <= 0
        _shot(page, tmp_path, "landing-375-evaluate")
        assert errors == [], errors
        browser.close()


def test_reduced_motion_holds_still(site_server: str):
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        page = browser.new_page(viewport={"width": 1440, "height": 900}, reduced_motion="reduce")
        _stub_latest_release(page)
        page.goto(site_server, wait_until="networkidle")
        page.wait_for_selector("canvas[data-bev=hero]", timeout=15000)
        _wait_canvas_drawn(page, "canvas[data-bev=hero]")
        assert _pixel_count(page, "canvas[data-bev=hero]") > 20
        # Sections are shown at once and the install block is not typed out.
        assert page.locator("[data-reveal][data-hidden]").count() == 0
        assert page.locator("[data-term]").text_content() == INSTALL
        assert (
            page.evaluate(
                "() => getComputedStyle(document.querySelector('.lm-cursor')).animationName"
            )
            == "none"
        )
        browser.close()


def _parse_meta_csp(html: str) -> dict[str, list[str]]:
    import re

    match = re.search(
        r'<meta\b[^>]*http-equiv="Content-Security-Policy"[^>]*content="([^"]+)"',
        html,
        re.IGNORECASE | re.DOTALL,
    )
    if match is None:
        match = re.search(
            r'<meta\b[^>]*content="([^"]+)"[^>]*http-equiv="Content-Security-Policy"',
            html,
            re.IGNORECASE | re.DOTALL,
        )
    assert match is not None, "Missing <meta http-equiv='Content-Security-Policy'>"
    directives: dict[str, list[str]] = {}
    for raw in match.group(1).split(";"):
        part = raw.strip()
        if not part:
            continue
        tokens = part.split()
        name = tokens[0].lower()
        assert name not in directives, f"Duplicate CSP directive: {name}"
        directives[name] = tokens[1:]
    return directives


def test_site_csp_meta_directives() -> None:
    import re

    if not (DIST_DIR / "index.html").is_file():
        _unavailable(f"site/dist missing at {DIST_DIR}. Run npm run build in site/.")
    for filename in ("index.html", "404.html", "tour.html"):
        html = (DIST_DIR / filename).read_text(encoding="utf-8")
        directives = _parse_meta_csp(html)
        assert directives.get("default-src") == ["'self'"], filename
        assert directives.get("script-src") == ["'self'"], filename
        assert directives.get("object-src") == ["'none'"], filename
        assert directives.get("base-uri") == ["'self'"], filename
        assert directives.get("connect-src") == ["'self'", "https://api.github.com"], filename
        assert directives.get("font-src") == ["'self'"], filename
        all_tokens = [tok for toks in directives.values() for tok in toks]
        assert "'unsafe-eval'" not in all_tokens, filename
        assert "*" not in all_tokens, filename
        for script_match in re.finditer(
            r"<script\b([^>]*)>(.*?)</script>", html, re.IGNORECASE | re.DOTALL
        ):
            attrs, body = script_match.group(1), script_match.group(2)
            assert "src=" in attrs.lower(), f"Inline <script> in {filename}"
            assert not body.strip(), f"Non-empty inline <script> in {filename}"


def test_site_csp_zero_violations_and_download_button(site_server: str) -> None:
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        for suffix in ("", "tour.html"):
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            _stub_latest_release(page)
            csp_console: list[str] = []

            def _on_console(msg: ConsoleMessage, bucket: list[str] = csp_console) -> None:
                text = msg.text
                if "content security policy" in text.lower() or "csp" in text.lower():
                    bucket.append(text)

            page.on("console", _on_console)
            page.add_init_script(
                "window.__SITE_CSP_VIOLATIONS__ = [];"
                "document.addEventListener('securitypolicyviolation', (e) => {"
                "  window.__SITE_CSP_VIOLATIONS__.push({"
                "    directive: e.violatedDirective, blockedURI: e.blockedURI"
                "  });"
                "});"
            )
            page.goto(f"{site_server}{suffix}", wait_until="networkidle")
            page.wait_for_timeout(500)
            if suffix == "":
                page.wait_for_selector("canvas[data-bev=hero]", timeout=15000)
                hrefs = page.evaluate(
                    "() => [...document.querySelectorAll('a[href]')]"
                    ".map((a) => a.getAttribute('href') || '')"
                )
                assert isinstance(hrefs, list)
                dl_links = [
                    str(h)
                    for h in cast(list[object], hrefs)
                    if str(h).startswith("https://") and "Coperceive_" in str(h)
                ]
                assert dl_links, f"Expected a resolved release download URL, got {hrefs}"
            violations = page.evaluate("() => window.__SITE_CSP_VIOLATIONS__")
            assert violations == [], f"CSP violations on {suffix or 'index.html'}: {violations}"
            assert csp_console == [], (
                f"Console CSP errors on {suffix or 'index.html'}: {csp_console}"
            )
            if suffix == "tour.html":
                assert _axe_serious(page) == [], "axe serious/critical violations on tour.html"
            page.close()
        browser.close()


# The leaderboard page (site/vite-leaderboard.ts renders site/leaderboard/board.json).
LEADERBOARD_BOARD = ROOT / "site" / "leaderboard" / "board.json"
LEADERBOARD_RENDER = ROOT / "site" / "src" / "leaderboard" / "render.ts"


def _leaderboard_checks(page: Page, url: str, tables: list[dict[str, object]]) -> None:
    """What every leaderboard page must show, in light and in dark: no request but the page
    itself, a caption naming the preset on every table, every value labelled in words."""
    requested: list[str] = []
    page.on("request", lambda req: requested.append(req.url))
    schemes: tuple[Literal["light", "dark"], ...] = ("light", "dark")
    for scheme in schemes:
        page.emulate_media(color_scheme=scheme)
        requested.clear()
        page.goto(url, wait_until="networkidle")
        others = [item for item in requested if item != url and not item.endswith("/favicon.ico")]
        assert others == [], f"the leaderboard page requested {others}"
        assert page.locator("h1").inner_text() == "Leaderboard"
        assert page.locator("script").count() == 0
        assert page.locator("table").count() == len(tables)
        for index, table in enumerate(tables):
            preset = cast(dict[str, object], table["preset"])
            caption = page.locator("caption").nth(index).inner_text()
            assert caption == f"Results scored under the evaluation preset {preset['id']} only"
            rows = page.locator("table").nth(index).locator("tbody tr")
            count = len(cast(list[object], table["rows"]))
            assert rows.count() == count
            assert rows.filter(has_text="Measured").count() == count
            ours = [cast(dict[str, object], row) for row in cast(list[object], table["rows"])]
            labelled = [row["model"] for row in ours if row["maintainers_run"]]
            assert rows.filter(has_text="Maintainers' run").count() == len(labelled)
        if not tables:
            assert page.get_by_role("heading", name="No results yet").is_visible()
        assert page.get_by_role("heading", name="Which runs are not listed").is_visible()
        submit = page.get_by_role("link", name="How to submit a result")
        assert submit.get_attribute("href") == "../docs/guides/leaderboard/"
        assert _axe_serious(page) == [], f"axe serious/critical violations ({scheme})"


def test_leaderboard_page_is_static_and_shows_the_committed_board(site_server: str) -> None:
    page_file = DIST_DIR / "leaderboard" / "index.html"
    assert page_file.is_file(), "the site build did not write leaderboard/index.html"
    html = page_file.read_text(encoding="utf-8")
    directives = _parse_meta_csp(html)
    assert directives.get("default-src") == ["'none'"]
    assert directives.get("style-src") == ["'unsafe-inline'"]
    assert "script-src" not in directives and "connect-src" not in directives
    assert "<script" not in html.lower()
    board = json.loads(LEADERBOARD_BOARD.read_text(encoding="utf-8"))
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        _leaderboard_checks(page, f"{site_server}leaderboard/", board["tables"])
        browser.close()


def test_leaderboard_tables_rank_within_one_preset_and_label_every_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Synthetic capsules, checked and grouped by coperceive and rendered by the site's own
    renderer, as the site build does."""
    from coperceive.repro.leaderboard import board_text, build_board, check_folder

    from tests.test_repro_leaderboard import pin_runtime_markers, submitted, write

    node = shutil.which("node")
    if node is None:
        _unavailable("node is not installed; the site build needs it too")
    if not AXE_PATH.is_file():
        _unavailable(f"axe-core missing at {AXE_PATH}. Run npm ci in site/.")
    pin_runtime_markers(monkeypatch)
    for card in (
        submitted(key="fusion-a", ap=0.61),
        submitted(key="fusion-b", ap=0.71),
        ours := submitted("opencood-style-v1", key="fusion-c", ap=0.9),
    ):
        write(tmp_path, card)
    (tmp_path / "maintainers.json").write_text(
        json.dumps({"maintainers_runs": [ours["id"]]}), encoding="utf-8"
    )
    entries, problems = check_folder(tmp_path)
    assert problems == []
    board = build_board(entries)
    (tmp_path / "board.json").write_text(board_text(board), encoding="utf-8")
    out = tmp_path / "page" / "index.html"
    out.parent.mkdir()
    source = json.dumps(str(tmp_path / "board.json"))
    script = (
        "import { readFileSync, writeFileSync } from 'node:fs';"
        f"import {{ parseBoard, renderBoard }} from {json.dumps(LEADERBOARD_RENDER.as_uri())};"
        f"const board = JSON.parse(readFileSync({source}, 'utf8'));"
        f"writeFileSync({json.dumps(str(out))}, renderBoard(parseBoard(board)));"
    )
    rendered = subprocess.run(
        [node, "--experimental-strip-types", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert rendered.returncode == 0, f"the site's renderer failed: {rendered.stderr}"
    tables = cast(list[dict[str, object]], board["tables"])
    assert [cast(dict[str, object], t["preset"])["id"] for t in tables] == [
        "coperceive-default-v1",
        "opencood-style-v1",
    ]
    with sync_playwright() as playwright:
        browser = _launch(playwright)
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        _leaderboard_checks(page, out.as_uri(), tables)
        first = page.locator("table").nth(0).locator("tbody tr")
        assert first.nth(0).locator("td").nth(0).inner_text() == "1"
        assert "fusion-b" in first.nth(0).inner_text()
        assert "fusion-a" in first.nth(1).inner_text()
        assert "Maintainers' run" not in page.locator("table").nth(0).inner_text()
        labelled = page.locator("table").nth(1).get_by_text("Maintainers' run", exact=True)
        assert labelled.is_visible()
        assert page.locator("table").nth(0).locator("thead th").all_inner_texts() == [
            "Rank",
            "Model",
            "mAP at IoU 0.5",
            "mAP at IoU 0.7",
            "Value",
            "Scenes scored",
            "GPU",
            "Capsule",
        ]
        browser.close()


# Builds of a copy of site/ (vite through node, without tsc), so a test can change its inputs.
SITE_DIR = ROOT / "site"
VITE_BIN = Path("node_modules") / "vite" / "bin" / "vite.js"


def _site_copy(tmp_path: Path) -> Path:
    """A copy of site/ without its packages and build output, using the checkout's packages."""
    node = shutil.which("node")
    if node is None:
        _unavailable("node is not installed; the site build needs it")
    if not (SITE_DIR / VITE_BIN).is_file():
        _unavailable(f"vite missing at {SITE_DIR / VITE_BIN}. Run npm ci in site/.")

    def _skip(folder: str, names: list[str]) -> set[str]:
        return {"node_modules", "dist"} & set(names) if Path(folder) == SITE_DIR else set()

    copy = tmp_path / "site"
    shutil.copytree(SITE_DIR, copy, ignore=_skip)
    (copy / "node_modules").symlink_to(SITE_DIR / "node_modules", target_is_directory=True)
    return copy


def _vite_build(site: Path) -> subprocess.CompletedProcess[str]:
    node = shutil.which("node")
    assert node is not None
    env = {key: value for key, value in os.environ.items() if key != "FORCE_COLOR"}
    env["NO_COLOR"] = "1"
    return subprocess.run(
        [node, str(site / VITE_BIN), "build"],
        cwd=site,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )


def _boarded_site(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """A site copy with one synthetic capsule, checked and put on the board by coperceive."""
    from coperceive.repro.leaderboard import board_text, build_board, check_folder

    from tests.test_repro_leaderboard import pin_runtime_markers, submitted, write

    site = _site_copy(tmp_path)
    pin_runtime_markers(monkeypatch)
    folder = site / "leaderboard"
    capsule = write(folder, submitted(key="fusion-a", ap=0.61))
    entries, problems = check_folder(folder)
    assert problems == []
    (folder / "board.json").write_text(board_text(build_board(entries)), encoding="utf-8")
    return site, capsule


def _assert_refused(site: Path, refusal: str) -> None:
    built = _vite_build(site)
    output = built.stdout + built.stderr
    assert built.returncode != 0, output
    assert refusal in output, output
    assert "ENOENT" not in output, output
    assert "404.html" not in output, output
    assert not (site / "dist" / "404.html").exists()


def test_site_build_stops_with_the_leaderboard_message_for_a_changed_capsule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A capsule changed after ``coperceive repro leaderboard build``: the site build stops
    with the leaderboard's own refusal, and no later hook replaces it with another error
    (it once ended with ENOENT from the step that copies dist/index.html to dist/404.html)."""
    site, capsule = _boarded_site(tmp_path, monkeypatch)
    capsule.write_bytes(capsule.read_bytes() + b"\n")
    _assert_refused(site, f"site/leaderboard/capsules/{capsule.name} is not on the board as it is.")


@pytest.mark.parametrize("problem", ["unlisted file", "listed file missing", "not a file"])
def test_site_build_stops_with_the_leaderboard_message_for_each_folder_problem(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, problem: str
) -> None:
    """The other problems of the capsules folder stop the build with their own refusal too."""
    site, capsule = _boarded_site(tmp_path, monkeypatch)
    if problem == "unlisted file":
        (capsule.parent / "card-000000000000.json").write_text("{}", encoding="utf-8")
        refusal = "site/leaderboard/capsules/card-000000000000.json is not on the board as it is."
    elif problem == "listed file missing":
        capsule.unlink()
        refusal = f"site/leaderboard/board.json lists {capsule.name}, which is not in capsules/."
    else:
        (capsule.parent / "notes").mkdir()
        refusal = "site/leaderboard/capsules/notes is not a file."
    _assert_refused(site, refusal)


def test_site_build_writes_the_pages_404_copy_and_nojekyll(tmp_path: Path) -> None:
    """A build of the committed site still writes the two GitHub Pages files."""
    site = _site_copy(tmp_path)
    built = _vite_build(site)
    assert built.returncode == 0, built.stdout + built.stderr
    dist = site / "dist"
    assert (dist / "404.html").read_bytes() == (dist / "index.html").read_bytes()
    assert (dist / ".nojekyll").read_bytes() == b""
    assert (dist / "leaderboard" / "index.html").is_file()


# Lighthouse 13's errors-in-console audit leaves out, by default, only lines that contain
# this text, meant for loads blocked through DevTools. The test reads that default from
# the installed Lighthouse, and fails if the block logs any browser error without it.
DEVTOOLS_BLOCKED_TEXT = "ERR_BLOCKED_BY_CLIENT.Inspector"
# Playwright's Request.failure for Chromium is the DevTools event's errorText, or its
# blockedReason when errorText is empty. A load blocked through Network.setBlockedURLs
# has blockedReason "inspector" and, in the pinned Playwright and Chromium, no errorText.
DEVTOOLS_BLOCKED_REASON = "inspector"
SYNTHETIC_CONSOLE_ERROR = "synthetic error for the gate test"
ERRORS_IN_CONSOLE_AUDIT = (
    ROOT / "site" / "node_modules" / "lighthouse" / "core" / "audits" / "errors-in-console.js"
)


def _lighthouse_default_ignored_patterns() -> list[str]:
    """The texts the installed Lighthouse's errors-in-console audit leaves out by default."""
    if not ERRORS_IN_CONSOLE_AUDIT.is_file():
        pytest.fail(
            f"Lighthouse's errors-in-console audit is not at {ERRORS_IN_CONSOLE_AUDIT}. "
            "Run npm ci in site/."
        )
    source = ERRORS_IN_CONSOLE_AUDIT.read_text(encoding="utf-8")
    match = re.search(r"ignoredPatterns:\s*\[([^\]]*)\]", source)
    assert match is not None, f"no default ignoredPatterns list in {ERRORS_IN_CONSOLE_AUDIT}"
    return re.findall(r"'([^']*)'", match.group(1))


def _lighthouse_script() -> Any:
    path = ROOT / "scripts" / "site" / "run_lighthouse.py"
    spec = importlib.util.spec_from_file_location("run_lighthouse_for_landing", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["run_lighthouse_for_landing"] = module
    spec.loader.exec_module(module)
    return module


def test_release_request_blocked_as_lighthouse_blocks_it_logs_no_counted_error(
    site_server: str,
) -> None:
    """The shipped page under the Lighthouse gate's block: no answer from GitHub, and no
    browser error left once the blocked-load line is set aside, while any other error is."""
    lighthouse = _lighthouse_script()
    assert lighthouse.LATEST_RELEASE_URL == LATEST_RELEASE_URL
    # The test sets aside exactly what the gate's Lighthouse leaves out, and nothing more.
    assert _lighthouse_default_ignored_patterns() == [DEVTOOLS_BLOCKED_TEXT]
    errors: list[str] = []
    failed: list[tuple[str, str]] = []
    answered: list[str] = []

    def _on_log(event: dict[str, Any]) -> None:
        entry = event["entry"]
        if entry["level"] == "error":
            errors.append(str(entry["text"]))

    def _on_console(msg: ConsoleMessage) -> None:
        if msg.type == "error":
            errors.append(msg.text)

    def _on_failed(request: Request) -> None:
        failed.append((request.url, request.failure or ""))

    def _on_response(response: Response) -> None:
        if response.url.startswith(lighthouse.GITHUB_API):
            answered.append(f"{response.status} {response.url}")

    def _on_page_error(error: object) -> None:
        errors.append(str(error))

    def _is_synthetic(msg: ConsoleMessage) -> bool:
        return msg.text == SYNTHETIC_CONSOLE_ERROR

    # The browser Lighthouse runs: the same executable and the same --chrome-flags. Read
    # before Playwright starts below, since resolve_chrome_path may start Playwright itself.
    chrome_path = lighthouse.resolve_chrome_path()
    command = lighthouse.lighthouse_command(site_server, "desktop", Path("unused"))
    flags = next(a for a in command if a.startswith("--chrome-flags=")).split("=", 1)[1]

    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(executable_path=chrome_path, args=flags.split())
        except Exception as exc:
            _unavailable(f"Failed to launch the browser Lighthouse uses ({chrome_path}): {exc}")
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        # Playwright types CDP parameters and results as bare dicts; keep them Any here.
        cdp: Any = page.context.new_cdp_session(page)
        cdp.on("Log.entryAdded", _on_log)
        page.on("console", _on_console)
        page.on("pageerror", _on_page_error)
        page.on("requestfailed", _on_failed)
        page.on("response", _on_response)
        cdp.send("Log.enable")
        cdp.send("Network.enable")
        # The same DevTools command Lighthouse sends for --blocked-url-patterns.
        cdp.send("Network.setBlockedURLs", {"urls": list(lighthouse.BLOCKED_URL_PATTERNS)})
        page.goto(site_server, wait_until="networkidle")
        page.wait_for_selector("canvas[data-bev=hero]", timeout=15000)

        assert answered == [], f"GitHub's API answered during the run: {answered}"
        release_failures = [why for url, why in failed if url == LATEST_RELEASE_URL]
        assert len(release_failures) == 1, f"release request not blocked once: {failed}"
        # Blocked through DevTools, not failed for another reason (a network error would
        # give an errorText such as net::ERR_NAME_NOT_RESOLVED, a policy block "csp").
        assert release_failures == [DEVTOOLS_BLOCKED_REASON], f"not a DevTools block: {failed}"
        # Lighthouse's errors-in-console drops a line when it contains an ignored pattern
        # (a substring match), so the same filter leaves what the audit would count.
        counted = [text for text in errors if DEVTOOLS_BLOCKED_TEXT not in text]
        assert counted == [], f"browser errors Lighthouse would count: {counted} (all: {errors})"

        with page.expect_console_message(_is_synthetic):
            page.evaluate("(text) => console.error(text)", SYNTHETIC_CONSOLE_ERROR)
        counted = [text for text in errors if DEVTOOLS_BLOCKED_TEXT not in text]
        assert counted == [SYNTHETIC_CONSOLE_ERROR]
        browser.close()
