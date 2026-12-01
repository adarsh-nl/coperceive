# SPDX-License-Identifier: Apache-2.0
"""The Linux AppImage build uses pinned, verified bundling tools.

CI run 46640294570 shipped an AppImage whose ``AppRun.wrapped`` was a 430-byte XML
body: the bundler saved an HTTP 618 response as AppRun.
``scripts/desktop/linux_bundle_tools.py`` puts verified copies where the bundler
looks first, and checks the finished build. These tests pin that behaviour, the
pins themselves and the workflow steps that use them. Nothing here downloads
from the internet; the HTTP tests use a local server.
"""

from __future__ import annotations

import hashlib
import http.server
import importlib.util
import json
import re
import sys
import threading
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "desktop" / "linux_bundle_tools.py"
CI_YML = ROOT / ".github" / "workflows" / "ci.yml"
RELEASE_YML = ROOT / ".github" / "workflows" / "release.yml"

_spec = importlib.util.spec_from_file_location("linux_bundle_tools", SCRIPT)
assert _spec is not None and _spec.loader is not None
lbt = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = lbt  # dataclasses look their module up by name
_spec.loader.exec_module(lbt)

# What run 46640294570 got back for AppRun: status 618 and an XML body.
XML_BODY = b'<?xml version="1.0" encoding="utf-8"?>\n<Error><Code>Blocked</Code></Error>\n'


def _elf(appimage: bool, size: int = 4096, fill: bytes = b"x") -> bytes:
    head = b"\x7fELF\x02\x01\x01\x00" + (b"AI\x02" if appimage else b"\x00\x00\x00")
    return head + fill * (size - len(head))


class _Server:
    """A local HTTP server: path -> (status, body), counting requests per path."""

    def __init__(self) -> None:
        self.routes: dict[str, tuple[int, bytes]] = {}
        self.hits: dict[str, int] = {}
        routes, hits = self.routes, self.hits

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                hits[self.path] = hits.get(self.path, 0) + 1
                status, body = routes.get(self.path, (404, b"not found"))
                self.send_response(status)
                self.send_header("Content-Type", "application/octet-stream")
                # A /cut/ path promises more bytes than it sends, then closes.
                promised = len(body) + (100 if self.path.startswith("/cut/") else 0)
                self.send_header("Content-Length", str(promised))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:
                return

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tool(self, name: str, body: bytes, *, appimage: bool, **kw: object):  # noqa: ANN201
        path = f"/{name}"
        return lbt.Tool(
            name=name,
            url=self.base + path,
            sha256=hashlib.sha256(body).hexdigest(),
            size=len(body),
            appimage=appimage,
            **kw,
        )

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Server]:
    for var in ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(var, raising=False)
    srv = _Server()
    yield srv
    srv.close()


# --- fetch ------------------------------------------------------------------


def test_the_run_46640294570_response_is_refused_and_nothing_is_written(
    server: _Server, tmp_path: Path
) -> None:
    good = _elf(appimage=False)
    tool = server.tool("AppRun-x86_64", good, appimage=False)
    server.routes["/AppRun-x86_64"] = (618, XML_BODY)

    with pytest.raises(lbt.ToolError) as err:
        lbt.fetch((tool,), tmp_path)

    message = str(err.value)
    assert "AppRun-x86_64" in message
    assert "618" in message
    assert "<?xml" in message  # what came back is shown
    assert not (tmp_path / "AppRun-x86_64").exists()
    assert list(tmp_path.iterdir()) == []
    assert server.hits["/AppRun-x86_64"] == 1  # one attempt, no retry


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        (XML_BODY, "not an ELF file"),
        (_elf(appimage=False), "no AppImage type-2 magic"),
        (_elf(appimage=True, fill=b"y"), "sha256"),
        (_elf(appimage=True)[:-1], "size"),
    ],
)
def test_a_200_with_the_wrong_bytes_is_refused(
    server: _Server, tmp_path: Path, body: bytes, reason: str
) -> None:
    tool = server.tool("linuxdeploy-x.AppImage", _elf(appimage=True), appimage=True)
    server.routes["/linuxdeploy-x.AppImage"] = (200, body)

    with pytest.raises(lbt.ToolError, match=re.escape(reason)):
        lbt.fetch((tool,), tmp_path)
    assert list(tmp_path.iterdir()) == []
    assert server.hits["/linuxdeploy-x.AppImage"] == 1


@pytest.mark.parametrize("status", [404, 500, 503])
def test_an_http_error_is_refused_after_one_attempt(
    server: _Server, tmp_path: Path, status: int
) -> None:
    tool = server.tool("runtime-x86_64", _elf(appimage=True), appimage=True)
    server.routes["/runtime-x86_64"] = (status, b"<html>busy</html>")

    with pytest.raises(lbt.ToolError, match=f"HTTP {status}"):
        lbt.fetch((tool,), tmp_path)
    assert server.hits["/runtime-x86_64"] == 1
    assert list(tmp_path.iterdir()) == []


def test_a_download_cut_short_is_a_clear_error_after_one_attempt(
    server: _Server, tmp_path: Path
) -> None:
    body = _elf(appimage=True)
    tool = replace(server.tool("runtime-x86_64", body, appimage=True), url=server.base + "/cut/rt")
    server.routes["/cut/rt"] = (200, body)

    with pytest.raises(lbt.ToolError, match="runtime-x86_64: GET .* failed"):
        lbt.fetch((tool,), tmp_path)
    assert server.hits["/cut/rt"] == 1
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("status", [203, 206])
def test_only_http_200_is_accepted_even_when_the_bytes_verify(
    server: _Server, tmp_path: Path, status: int
) -> None:
    body = _elf(appimage=False)
    tool = server.tool("AppRun-x86_64", body, appimage=False)
    server.routes["/AppRun-x86_64"] = (status, body)

    with pytest.raises(lbt.ToolError, match=f"returned HTTP {status}"):
        lbt.fetch((tool,), tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_an_unreachable_host_is_a_clear_error(tmp_path: Path) -> None:
    tool = lbt.Tool("AppRun-x86_64", "http://127.0.0.1:9/AppRun", "0" * 64, 1, False)
    with pytest.raises(lbt.ToolError, match="AppRun-x86_64: GET http://127.0.0.1:9/AppRun failed"):
        lbt.fetch((tool,), tmp_path)


def test_the_pinned_files_are_placed_executable_under_the_bundler_names(
    server: _Server, tmp_path: Path
) -> None:
    apprun, linuxdeploy = _elf(appimage=False), _elf(appimage=True, fill=b"L")
    tools = (
        server.tool("AppRun-x86_64", apprun, appimage=False),
        server.tool("linuxdeploy-07333c6-x86_64.AppImage", linuxdeploy, appimage=True),
    )
    server.routes["/AppRun-x86_64"] = (200, apprun)
    server.routes["/linuxdeploy-07333c6-x86_64.AppImage"] = (200, linuxdeploy)

    report = lbt.fetch(tools, tmp_path / "tauri")

    assert (tmp_path / "tauri" / "AppRun-x86_64").read_bytes() == apprun
    placed = tmp_path / "tauri" / "linuxdeploy-07333c6-x86_64.AppImage"
    assert placed.read_bytes() == linuxdeploy
    assert placed.stat().st_mode & 0o111
    assert sorted(p.name for p in (tmp_path / "tauri").iterdir()) == [
        "AppRun-x86_64",
        "linuxdeploy-07333c6-x86_64.AppImage",
    ]
    assert all("downloaded and verified" in line for line in report)


def test_a_verified_file_already_in_place_is_not_downloaded_again(
    server: _Server, tmp_path: Path
) -> None:
    body = _elf(appimage=False)
    tool = server.tool("AppRun-x86_64", body, appimage=False)
    (tmp_path / "AppRun-x86_64").write_bytes(body)

    assert "already in" in lbt.fetch((tool,), tmp_path)[0]
    assert server.hits == {}


def test_linuxdeploy_after_the_bundler_zeroed_its_magic_still_verifies(
    server: _Server, tmp_path: Path
) -> None:
    body = _elf(appimage=True)
    tool = server.tool("linuxdeploy.AppImage", body, appimage=True, bundler_zeroes_magic=True)
    (tmp_path / "linuxdeploy.AppImage").write_bytes(body[:8] + b"\0\0\0" + body[11:])

    lbt.fetch((tool,), tmp_path)
    assert server.hits == {}

    # Only that patch: any other tool with zeroed magic is refused.
    other = replace(tool, name="plugin.AppImage", bundler_zeroes_magic=False)
    (tmp_path / "plugin.AppImage").write_bytes(body[:8] + b"\0\0\0" + body[11:])
    with pytest.raises(lbt.ToolError, match="already there and is not the pinned file"):
        lbt.fetch((other,), tmp_path)


def test_a_wrong_file_already_in_place_is_refused_and_left_alone(
    server: _Server, tmp_path: Path
) -> None:
    tool = server.tool("AppRun-x86_64", _elf(appimage=False), appimage=False)
    (tmp_path / "AppRun-x86_64").write_bytes(XML_BODY)

    with pytest.raises(lbt.ToolError, match="Remove it"):
        lbt.fetch((tool,), tmp_path)
    assert (tmp_path / "AppRun-x86_64").read_bytes() == XML_BODY
    assert server.hits == {}


def test_fetch_exports_the_runtime_for_appimagetool(
    server: _Server, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bodies = {t.name: _elf(appimage=t.appimage) for t in lbt.TOOLS}
    tools = tuple(server.tool(t.name, bodies[t.name], appimage=t.appimage) for t in lbt.TOOLS)
    for name, body in bodies.items():
        server.routes[f"/{name}"] = (200, body)
    monkeypatch.setattr(lbt, "TOOLS", tools)
    env_file = tmp_path / "github_env"

    assert (
        lbt.main(["fetch", "--dest", str(tmp_path / "tauri"), "--github-env", str(env_file)]) == 0
    )
    assert env_file.read_text() == f"LDAI_RUNTIME_FILE={tmp_path / 'tauri' / 'runtime-x86_64'}\n"
    assert (tmp_path / "tauri" / "runtime-x86_64").read_bytes() == bodies["runtime-x86_64"]


def test_main_reports_a_refusal_as_a_workflow_error(
    server: _Server,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tool = server.tool("AppRun-x86_64", _elf(appimage=False), appimage=False)
    server.routes["/AppRun-x86_64"] = (618, XML_BODY)
    monkeypatch.setattr(lbt, "TOOLS", (tool,))

    assert lbt.main(["fetch", "--dest", str(tmp_path)]) == 1
    assert capsys.readouterr().err.startswith("::error title=AppImage tools::AppRun-x86_64")


def test_the_default_tools_dir_is_the_bundlers_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
    assert lbt.default_tools_dir() == tmp_path / "xdg" / "tauri"
    monkeypatch.setenv("XDG_CACHE_HOME", "relative/ignored")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert lbt.default_tools_dir() == tmp_path / "home" / ".cache" / "tauri"


# --- verify-build --------------------------------------------------------------

_BUNDLING = (
    "    Bundling [tauri_bundler::bundle::linux::appimage::linuxdeploy] "
    "Coperceive_0.1.2_amd64.AppImage\n"
)
_TOOL_RUN = (
    "[appimage/stderr] Running command: /tmp/appimage_extracted_x/usr/bin/appimagetool "
    '"/w/Coperceive.AppDir" "/w/Coperceive_0.1.2_amd64.AppImage" --runtime-file /c/runtime-x86_64\n'
)


def test_a_clean_build_log_passes() -> None:
    lbt.check_build_log(_BUNDLING + _TOOL_RUN)


@pytest.mark.parametrize(
    "line",
    [
        # Copied from run 46640294570's log.
        " Downloading [tauri_bundler::utils::http_utils] https://github.com/tauri-apps/"
        "binary-releases/releases/download/apprun-old/AppRun-x86_64\n",
        "\x1b[32m Downloading\x1b[0m [tauri_bundler::utils::http_utils] https://example/x\n",
        "[appimage/stderr] Downloading runtime file from https://github.com/AppImage/"
        "type2-runtime/releases/download/continuous/runtime-x86_64\n",
    ],
)
def test_a_build_that_downloaded_a_tool_fails(line: str) -> None:
    with pytest.raises(lbt.ToolError, match="downloaded a bundling tool"):
        lbt.check_build_log(_BUNDLING + line + _TOOL_RUN)


def test_a_build_log_without_the_runtime_file_fails() -> None:
    with pytest.raises(lbt.ToolError, match="without --runtime-file"):
        lbt.check_build_log(_BUNDLING + _TOOL_RUN.replace(" --runtime-file /c/runtime-x86_64", ""))


@pytest.mark.parametrize("text", ["", "Finished release\n", _BUNDLING])
def test_an_empty_or_partial_build_log_fails(text: str) -> None:
    with pytest.raises(lbt.ToolError):
        lbt.check_build_log(text)


def test_apprun_wrapped_must_be_the_pinned_apprun(tmp_path: Path) -> None:
    good = _elf(appimage=False)
    pin = lbt.Tool("AppRun-x86_64", "https://x", hashlib.sha256(good).hexdigest(), len(good), False)
    wrapped = tmp_path / "AppRun.wrapped"

    wrapped.write_bytes(good)
    lbt.check_apprun_wrapped(wrapped, pin)

    wrapped.write_bytes(XML_BODY)
    with pytest.raises(lbt.ToolError, match=r"not an ELF file.*<\?xml"):
        lbt.check_apprun_wrapped(wrapped, pin)

    wrapped.unlink()
    (tmp_path / "target").write_bytes(good)
    wrapped.symlink_to(tmp_path / "target")
    with pytest.raises(lbt.ToolError, match="not a regular file"):
        lbt.check_apprun_wrapped(wrapped, pin)


def test_a_file_that_is_not_an_appimage_is_refused(tmp_path: Path) -> None:
    fake = tmp_path / "Coperceive.AppImage"
    fake.write_bytes(XML_BODY)
    with pytest.raises(lbt.ToolError, match="not an AppImage type-2 file"):
        lbt.check_appimage(fake)


# --- the pins ------------------------------------------------------------------


def test_the_pins_are_complete_and_well_formed() -> None:
    names = [t.name for t in lbt.TOOLS]
    assert names == [
        "AppRun-x86_64",
        "linuxdeploy-07333c6-x86_64.AppImage",
        "linuxdeploy-plugin-appimage.AppImage",
        "runtime-x86_64",
    ]
    for tool in lbt.TOOLS:
        assert re.fullmatch(r"[0-9a-f]{64}", tool.sha256), tool.name
        assert tool.url.startswith("https://github.com/"), tool.name
        assert tool.size > 0
    assert [t.name for t in lbt.TOOLS if t.bundler_zeroes_magic] == [
        "linuxdeploy-07333c6-x86_64.AppImage"
    ]
    assert lbt.APPRUN.name == "AppRun-x86_64"
    assert lbt.RUNTIME.name == "runtime-x86_64"


def test_the_pins_follow_the_tauri_cli_in_the_lockfile() -> None:
    """A Tauri CLI bump can change the bundler's tool URLs and names: re-pin with it."""
    lock = json.loads((ROOT / "web" / "package-lock.json").read_text())
    version = lock["packages"]["node_modules/@tauri-apps/cli"]["version"]
    assert version == lbt.PINNED_FOR_TAURI_CLI, (
        f"@tauri-apps/cli is {version}, the AppImage tool pins are for "
        f"{lbt.PINNED_FOR_TAURI_CLI}. Check its tauri-bundler's prepare_tools "
        "(bundle/linux/appimage/linuxdeploy.rs) and update scripts/desktop/linux_bundle_tools.py."
    )


# --- the workflows ---------------------------------------------------------------


def _job(path: Path, start: str, end: str) -> str:
    text = path.read_text()
    return text[text.index(start) : text.index(end)]


def _step(job: str, name: str) -> tuple[int, str]:
    start = job.index(f"- name: {name}")
    nxt = job.find("\n      - ", start + 1)
    return start, job[start : nxt if nxt != -1 else len(job)]


@pytest.mark.parametrize(
    ("path", "start", "end", "build", "first_use"),
    [
        (
            CI_YML,
            "  desktop-linux:",
            "  desktop-windows:",
            "Build Tauri Desktop (AppImage and deb)",
            "Verify packaged app ships the viewer bundle",
        ),
        (
            RELEASE_YML,
            "  build-linux:",
            "  publish-release:",
            "Build Tauri Desktop (deb, AppImage & updater)",
            "Verify packaged app ships the viewer bundle",
        ),
    ],
)
def test_the_linux_jobs_build_with_pinned_tools_and_verify_the_appimage(
    path: Path, start: str, end: str, build: str, first_use: str
) -> None:
    job = _job(path, start, end)
    fetch_at, fetch = _step(job, "Fetch pinned AppImage bundling tools")
    build_at, build_step = _step(job, build)
    verify_at, verify = _step(job, "Verify the AppImage was built with the pinned tools")
    use_at, _ = _step(job, first_use)

    assert "python3 scripts/desktop/linux_bundle_tools.py fetch" in fetch
    assert '--github-env "$GITHUB_ENV"' in fetch
    assert "set -o pipefail" in build_step
    assert "--bundles" in build_step and "appimage" in build_step
    assert '| tee "$RUNNER_TEMP/tauri-build.log"' in build_step
    assert "python3 scripts/desktop/linux_bundle_tools.py verify-build" in verify
    assert '--log "$RUNNER_TEMP/tauri-build.log"' in verify
    assert "*.AppImage" in verify

    # Fetch before the build; verify right after it, before anything uses the image.
    assert fetch_at < build_at < verify_at < use_at
    assert verify_at < job.index("Run Linux Smoke Test on the AppImage")
    assert verify_at < job.index("actions/upload-artifact@v4")
    for body in (fetch, build_step, verify):
        assert "continue-on-error" not in body
        assert "retry" not in body.lower()
        assert "\n        if:" not in body  # never skipped
        assert "|| true" not in body
    # The only tauri build in the job is the one whose log is checked.
    assert job.count("npm run tauri build") == 1
