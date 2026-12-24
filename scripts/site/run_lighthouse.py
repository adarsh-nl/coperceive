# SPDX-License-Identifier: MIT
"""Run Lighthouse audits (desktop and mobile) against site/dist and report scores.

The build is served under ``/coperceive/``, as GitHub Pages serves it, so the
audited page loads its scripts and styles, and text assets are gzipped as Pages
serves them. Usage:
``python scripts/site/run_lighthouse.py [DIST_DIR]``. Reports go next to the
build; ``COPERCEIVE_ARTIFACT_DIR`` (if set) also receives copies. ``CHROME_PATH``
overrides the browser.

The page asks GitHub for the latest release when it loads. Lighthouse blocks that
one request, so the run itself never depends on GitHub answering, and the gate fails
if a report shows any request to GitHub's API got an answer.
"""

from __future__ import annotations

import argparse
import functools
import gzip
import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, cast

SITE_DIR = Path(__file__).resolve().parents[2] / "site"
_ARTIFACT = os.environ.get("COPERCEIVE_ARTIFACT_DIR", "")
ARTIFACT_DIR = Path(_ARTIFACT) if _ARTIFACT else None
BASE = "/coperceive/"

# Measured on release/v0.1.4 (ce70d357, 3 runs, srun job 911714, 2026-12-22):
#   Desktop: perf 99/99/99, a11y 100, best-practices 100, seo 100
#   Mobile:  perf 95/96/94, a11y 100, best-practices 100, seo 100
# Gates: a11y/best-practices/seo >= base; performance >= base - 5.
LIGHTHOUSE_GATES: dict[str, dict[str, int]] = {
    "desktop": {"performance": 94, "accessibility": 100, "best-practices": 100, "seo": 100},
    "mobile": {"performance": 89, "accessibility": 100, "best-practices": 100, "seo": 100},
}

# The landing page asks for this URL at run time (site/src/download/releaseLoad.ts) and
# shows the release embedded at build time when the answer fails. Lighthouse blocks it
# through DevTools (--blocked-url-patterns, which sends Network.setBlockedURLs), so the
# request never leaves the machine and the audited page is the shipped one in the state a
# visitor sees when GitHub does not answer. Chrome logs the blocked load as
# net::ERR_BLOCKED_BY_CLIENT.Inspector, which Lighthouse 13's errors-in-console audit
# leaves out by default; every other console error still counts against best-practices.
GITHUB_API = "https://api.github.com/"
LATEST_RELEASE_URL = GITHUB_API + "repos/adarsh-nl/coperceive/releases/latest"
BLOCKED_URL_PATTERNS = (LATEST_RELEASE_URL,)


def resolve_chrome_path() -> str:
    env_path = os.environ.get("CHROME_PATH")
    if env_path:
        return env_path
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            return p.chromium.executable_path
    except Exception:
        return str(Path.home() / ".cache/ms-playwright/chromium-1248/chrome-linux64/chrome")


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    """Static files, gzipped like GitHub Pages gzips text assets, so the simulated
    mobile network sees the bytes a visitor would download."""

    GZIP_TYPES = (".html", ".js", ".css", ".svg", ".json", ".txt", ".xml")

    def log_message(self, format: str, *args: object) -> None:
        pass

    def do_GET(self) -> None:
        path = Path(self.translate_path(self.path))
        if path.is_dir():
            path = path / "index.html"
        accepts = "gzip" in self.headers.get("Accept-Encoding", "")
        if not (accepts and path.is_file() and path.suffix in self.GZIP_TYPES):
            super().do_GET()
            return
        body = gzip.compress(path.read_bytes(), compresslevel=6, mtime=0)
        self.send_response(200)
        self.send_header("Content-Type", self.guess_type(str(path)))
        self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _audit_items(report: Any, audit_id: str) -> list[dict[str, object]] | None:
    """The table rows of one audit in a Lighthouse JSON report, or None when it has none."""
    try:
        items: object = report["audits"][audit_id]["details"]["items"]
    except (KeyError, TypeError):
        return None
    if not isinstance(items, list):
        return None
    return [cast(dict[str, object], i) for i in cast(list[object], items) if isinstance(i, dict)]


def console_errors(report: Any) -> list[str]:
    """The browser errors the errors-in-console audit counted, so a failed gate names them."""
    items = _audit_items(report, "errors-in-console") or []
    return [str(item.get("description") or item.get("source") or "") for item in items]


def github_answers(report: Any) -> list[str]:
    """One line per request to GitHub's API that got an answer during the run.

    Empty when none did. A blocked request keeps Lighthouse's status code -1, so a
    positive code means the request reached GitHub and the scores depended on it.
    """
    items = _audit_items(report, "network-requests")
    if items is None:
        return [
            "the report has no network-requests audit, so it cannot show that GitHub's API "
            "was not asked; check the Lighthouse version in site/package.json"
        ]
    problems: list[str] = []
    for item in items:
        url, status = str(item.get("url", "")), item.get("statusCode")
        if url.startswith(GITHUB_API) and isinstance(status, int | float) and status > 0:
            problems.append(
                f"{url} answered {int(status)}: the run reached GitHub's API, so its scores "
                "depend on GitHub; add the URL to BLOCKED_URL_PATTERNS"
            )
    return problems


def lighthouse_command(url: str, mode: str, output_base: Path) -> list[str]:
    cmd = [
        str(SITE_DIR / "node_modules" / ".bin" / "lighthouse"),
        url,
        "--output=json,html",
        f"--output-path={output_base}",
        (
            "--chrome-flags=--headless=new --no-sandbox --disable-dev-shm-usage "
            "--use-gl=angle --use-angle=swiftshader --enable-unsafe-swiftshader"
        ),
        *(f"--blocked-url-patterns={pattern}" for pattern in BLOCKED_URL_PATTERNS),
        "--quiet",
    ]
    if mode == "desktop":
        cmd.append("--preset=desktop")
    return cmd


def run_audit(
    url: str, mode: str, dist_dir: Path, chrome_path: str
) -> tuple[dict[str, int], list[str]]:
    """Scores per category, and what shows the run reached GitHub (see github_answers)."""
    print(f"\n--- Running Lighthouse Audit ({mode}) ---")
    cmd = lighthouse_command(url, mode, dist_dir / f"lighthouse-{mode}")
    env = os.environ.copy()
    env["CHROME_PATH"] = chrome_path

    res = subprocess.run(cmd, env=env, cwd=str(SITE_DIR), capture_output=True, text=True)
    if res.returncode != 0:
        print(f"Lighthouse failed with code {res.returncode}:")
        print(res.stderr)
        sys.exit(res.returncode)

    json_path = dist_dir / f"lighthouse-{mode}.report.json"
    with open(json_path) as f:
        data = json.load(f)

    categories = data.get("categories", {})
    scores = {
        cat: round(categories[cat]["score"] * 100)
        for cat in ["performance", "accessibility", "best-practices", "seo"]
        if cat in categories and categories[cat].get("score") is not None
    }

    print(f"Results for {mode.upper()}:")
    for cat, score in scores.items():
        print(f"  {cat:15s}: {score}/100")
    for error in console_errors(data):
        print(f"  console error: {error}")

    if ARTIFACT_DIR is not None and ARTIFACT_DIR.is_dir():
        shutil.copy2(json_path, ARTIFACT_DIR / f"lighthouse-{mode}.report.json")
        html_path = dist_dir / f"lighthouse-{mode}.report.html"
        if html_path.exists():
            shutil.copy2(html_path, ARTIFACT_DIR / f"lighthouse-{mode}.report.html")

    return scores, github_answers(data)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dist_dir", nargs="?", default=str(SITE_DIR / "dist"))
    parser.add_argument(
        "--enforce-gates",
        action="store_true",
        default=False,
        help=(
            "Fail non-zero if any Lighthouse score drops below LIGHTHOUSE_GATES, or if a "
            "request to GitHub's API got an answer during the run."
        ),
    )
    args = parser.parse_args(argv)
    dist_dir = Path(args.dist_dir).resolve()
    if not (dist_dir / "index.html").is_file():
        sys.exit(f"site/dist does not exist at {dist_dir}. Run 'npm run build' first.")

    chrome_path = resolve_chrome_path()
    # Serve the build under /coperceive/: index.html loads /coperceive/assets/...
    root = Path(tempfile.mkdtemp(prefix="lighthouse-root-"))
    (root / BASE.strip("/")).symlink_to(dist_dir, target_is_directory=True)
    handler = functools.partial(QuietHandler, directory=str(root))
    # Bind port 0 directly so no other process can take the port in between (L1/G16).
    httpd = http.server.HTTPServer(("127.0.0.1", 0), handler)
    port = int(httpd.server_address[1])
    server_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    server_thread.start()
    base_url = f"http://127.0.0.1:{port}{BASE}"
    time.sleep(0.3)

    try:
        desktop_scores, desktop_github = run_audit(base_url, "desktop", dist_dir, chrome_path)
        mobile_scores, mobile_github = run_audit(base_url, "mobile", dist_dir, chrome_path)
        reached_github = [f"desktop: {p}" for p in desktop_github]
        reached_github += [f"mobile: {p}" for p in mobile_github]
        for problem in reached_github:
            print(f"GitHub was asked: {problem}")

        summary = {
            "desktop": desktop_scores,
            "mobile": mobile_scores,
        }
        with open(dist_dir / "lighthouse_summary.json", "w") as f:
            json.dump(summary, f, indent=2)

        if ARTIFACT_DIR is not None and ARTIFACT_DIR.is_dir():
            with open(ARTIFACT_DIR / "lighthouse_summary.json", "w") as f:
                json.dump(summary, f, indent=2)

        print("\n=== Lighthouse Audit Complete ===")
        print(json.dumps(summary, indent=2))

        if args.enforce_gates:
            failures: list[str] = list(reached_github)
            for mode, thresholds in LIGHTHOUSE_GATES.items():
                got = summary[mode]
                for cat, minimum in thresholds.items():
                    actual = got.get(cat, 0)
                    if actual < minimum:
                        failures.append(f"{mode}.{cat}={actual} < {minimum}")
            if failures:
                sys.exit("Lighthouse quality gate failed: " + ", ".join(failures))
    finally:
        httpd.shutdown()
        httpd.server_close()
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    main()
