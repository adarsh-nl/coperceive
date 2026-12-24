# SPDX-License-Identifier: Apache-2.0
"""The Lighthouse run never depends on GitHub answering the landing page's release request.

Lighthouse is not run here: a fake ``subprocess.run`` writes synthetic Lighthouse reports
(made-up scores and console lines, no real run), so these tests check the command the gate
runs and how the gate reads a report.
"""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "site" / "run_lighthouse.py"
RELEASE_LOAD = REPO_ROOT / "site" / "src" / "download" / "releaseLoad.ts"
VITE_CONFIG = REPO_ROOT / "site" / "vite.config.ts"

ALL_PASS = {"performance": 1.0, "accessibility": 1.0, "best-practices": 1.0, "seo": 1.0}
SYNTHETIC_ERROR = "Uncaught TypeError: synthetic failure for the gate test"


def _load() -> Any:
    spec = importlib.util.spec_from_file_location("run_lighthouse_under_test", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["run_lighthouse_under_test"] = module
    spec.loader.exec_module(module)
    return module


def _page_release_url(source: Path) -> str:
    found = re.findall(r'const LATEST = "([^"]+)";', source.read_text(encoding="utf-8"))
    assert len(found) == 1, f"expected one LATEST constant in {source}"
    return found[0]


def _report(
    scores: dict[str, float], console: list[str], requests: list[tuple[str, int]] | None
) -> dict[str, object]:
    audits: dict[str, object] = {
        "errors-in-console": {"details": {"items": [{"description": t} for t in console]}}
    }
    if requests is not None:
        items = [{"url": url, "statusCode": status} for url, status in requests]
        audits["network-requests"] = {"details": {"items": items}}
    return {
        "categories": {name: {"score": value} for name, value in scores.items()},
        "audits": audits,
    }


def _blocked_release() -> list[tuple[str, int]]:
    # What Lighthouse records for a request it blocked: no response, status code -1. The URL
    # comes from the page's source, so these tests do not lean on the script's own constant.
    return [("http://127.0.0.1:1/coperceive/", 200), (_page_release_url(RELEASE_LOAD), -1)]


def _fake_lighthouse(
    monkeypatch: pytest.MonkeyPatch, lighthouse: Any, report: dict[str, object]
) -> list[list[str]]:
    commands: list[list[str]] = []

    def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        commands.append(cmd)
        base = next(a.split("=", 1)[1] for a in cmd if a.startswith("--output-path="))
        Path(f"{base}.report.json").write_text(json.dumps(report), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(lighthouse.subprocess, "run", fake_run)
    monkeypatch.setattr(lighthouse, "resolve_chrome_path", lambda: "/nonexistent/chrome")
    monkeypatch.setattr(lighthouse, "ARTIFACT_DIR", None)
    return commands


def _dist(tmp_path: Path) -> Path:
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<!doctype html><title>t</title>", encoding="utf-8")
    return dist


def test_gate_blocks_exactly_the_release_url_the_page_and_build_request() -> None:
    lighthouse = _load()
    assert lighthouse.LATEST_RELEASE_URL == _page_release_url(RELEASE_LOAD)
    assert lighthouse.LATEST_RELEASE_URL == _page_release_url(VITE_CONFIG)
    assert tuple(lighthouse.BLOCKED_URL_PATTERNS) == (lighthouse.LATEST_RELEASE_URL,)


def test_each_lighthouse_run_blocks_the_release_request_and_skips_no_audit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    lighthouse = _load()
    url = _page_release_url(RELEASE_LOAD)
    dist = _dist(tmp_path)
    report = _report(ALL_PASS, [], [("https://api.github.com/x", -1)])
    commands = _fake_lighthouse(monkeypatch, lighthouse, report)
    lighthouse.main(["--enforce-gates", str(dist)])
    assert len(commands) == 2
    for cmd in commands:
        blocked = [a for a in cmd if a.startswith("--blocked-url-patterns")]
        assert blocked == [f"--blocked-url-patterns={url}"]
        changes_audits = ("--config-path", "--only-audits", "--skip-audits", "--only-categories")
        assert not [a for a in cmd if a.startswith(changes_audits)], cmd


def test_gate_passes_when_the_release_request_was_blocked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lighthouse = _load()
    dist = _dist(tmp_path)
    _fake_lighthouse(monkeypatch, lighthouse, _report(ALL_PASS, [], _blocked_release()))
    lighthouse.main(["--enforce-gates", str(dist)])
    summary = json.loads((dist / "lighthouse_summary.json").read_text(encoding="utf-8"))
    assert summary["desktop"] == {name: 100 for name in ALL_PASS}
    assert "GitHub was asked" not in capsys.readouterr().out


def test_any_other_console_error_still_fails_the_gate_and_is_named(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lighthouse = _load()
    dist = _dist(tmp_path)
    scores = {**ALL_PASS, "best-practices": 0.96}
    report = _report(scores, [SYNTHETIC_ERROR], _blocked_release())
    _fake_lighthouse(monkeypatch, lighthouse, report)
    with pytest.raises(SystemExit) as raised:
        lighthouse.main(["--enforce-gates", str(dist)])
    message = str(raised.value)
    assert "desktop.best-practices=96 < 100" in message
    assert "mobile.best-practices=96 < 100" in message
    assert f"console error: {SYNTHETIC_ERROR}" in capsys.readouterr().out


@pytest.mark.parametrize("status", [200, 403])
def test_gate_fails_when_any_github_api_request_got_an_answer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, status: int
) -> None:
    lighthouse = _load()
    dist = _dist(tmp_path)
    answered = "https://api.github.com/repos/example/other/releases"
    requests = [*_blocked_release(), (answered, status)]
    _fake_lighthouse(monkeypatch, lighthouse, _report(ALL_PASS, [], requests))
    with pytest.raises(SystemExit) as raised:
        lighthouse.main(["--enforce-gates", str(dist)])
    message = str(raised.value)
    assert f"desktop: {answered} answered {status}: the run reached GitHub's API" in message
    assert f"mobile: {answered} answered {status}" in message
    assert _page_release_url(RELEASE_LOAD) not in message


def test_gate_fails_when_the_report_cannot_show_github_was_not_asked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    lighthouse = _load()
    dist = _dist(tmp_path)
    _fake_lighthouse(monkeypatch, lighthouse, _report(ALL_PASS, [], None))
    with pytest.raises(SystemExit) as raised:
        lighthouse.main(["--enforce-gates", str(dist)])
    assert "has no network-requests audit" in str(raised.value)


def test_without_enforce_gates_a_github_answer_is_reported_not_fatal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lighthouse = _load()
    dist = _dist(tmp_path)
    url = _page_release_url(RELEASE_LOAD)
    _fake_lighthouse(monkeypatch, lighthouse, _report(ALL_PASS, [], [(url, 403)]))
    lighthouse.main([str(dist)])
    assert f"GitHub was asked: desktop: {url} answered 403" in capsys.readouterr().out
