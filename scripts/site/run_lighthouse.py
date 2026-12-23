# SPDX-License-Identifier: MIT
"""Run Lighthouse audits (desktop and mobile) against site/dist and report scores.

The build is served under ``/coperceive/``, as GitHub Pages serves it, so the
audited page loads its scripts and styles, and text assets are gzipped as Pages
serves them. Usage:
``python scripts/site/run_lighthouse.py [DIST_DIR]``. Reports go next to the
build; ``COPERCEIVE_ARTIFACT_DIR`` (if set) also receives copies. ``CHROME_PATH``
overrides the browser.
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


def run_audit(url: str, mode: str, dist_dir: Path, chrome_path: str) -> dict[str, int]:
    print(f"\n--- Running Lighthouse Audit ({mode}) ---")
    output_base = dist_dir / f"lighthouse-{mode}"
    cmd = [
        str(SITE_DIR / "node_modules" / ".bin" / "lighthouse"),
        url,
        "--output=json,html",
        f"--output-path={output_base}",
        (
            "--chrome-flags=--headless=new --no-sandbox --disable-dev-shm-usage "
            "--use-gl=angle --use-angle=swiftshader --enable-unsafe-swiftshader"
        ),
        "--quiet",
    ]
    if mode == "desktop":
        cmd.append("--preset=desktop")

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

    if ARTIFACT_DIR is not None and ARTIFACT_DIR.is_dir():
        shutil.copy2(json_path, ARTIFACT_DIR / f"lighthouse-{mode}.report.json")
        html_path = dist_dir / f"lighthouse-{mode}.report.html"
        if html_path.exists():
            shutil.copy2(html_path, ARTIFACT_DIR / f"lighthouse-{mode}.report.html")

    return scores


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dist_dir", nargs="?", default=str(SITE_DIR / "dist"))
    parser.add_argument(
        "--enforce-gates",
        action="store_true",
        default=False,
        help="Fail non-zero if any Lighthouse score drops below LIGHTHOUSE_GATES.",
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
        desktop_scores = run_audit(base_url, "desktop", dist_dir, chrome_path)
        mobile_scores = run_audit(base_url, "mobile", dist_dir, chrome_path)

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
            failures: list[str] = []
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
