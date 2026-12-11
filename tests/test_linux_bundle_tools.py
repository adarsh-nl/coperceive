# SPDX-License-Identifier: Apache-2.0
"""The Linux AppImage build uses pinned, verified bundling tools.

CI run 46640294570 shipped an AppImage whose ``AppRun.wrapped`` was a 430-byte XML
body: the bundler saved an HTTP 618 response as AppRun.
``scripts/desktop/linux_bundle_tools.py`` puts verified copies where the bundler
looks first, and checks the finished build. Tagged tools are pinned by SHA-256;
the ``continuous`` ones are type-checked and their hash logged. These tests pin
that behaviour, the tool list and the workflow steps that use it. Nothing here
downloads from the internet; the HTTP tests use a local server.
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
                # A /cut/ path promises more bytes than it sends, then closes; a
                # /nolen/ path sends no Content-Length (HTTP/1.0: body until close).
                if not self.path.startswith("/nolen/"):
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
        """A pinned tool whose pin is ``body``."""
        return lbt.Tool(
            name=name,
            url=f"{self.base}/{name}",
            appimage=appimage,
            sha256=hashlib.sha256(body).hexdigest(),
            size=len(body),
            **kw,
        )

    def checked(  # noqa: ANN201
        self, name: str, *, appimage: bool = True, size_range: tuple[int, int] = (1024, 10**6)
    ):
        """A type-checked (``continuous``) tool: no hash, a size range."""
        return lbt.Tool(
            name=name, url=f"{self.base}/{name}", appimage=appimage, size_range=size_range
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


@pytest.mark.parametrize("pinned", [True, False], ids=["pinned", "continuous"])
def test_the_run_46640294570_response_is_refused_and_nothing_is_written(
    server: _Server, tmp_path: Path, pinned: bool
) -> None:
    name = "AppRun-x86_64" if pinned else "runtime-x86_64"
    if pinned:
        tool = server.tool(name, _elf(appimage=False), appimage=False)
    else:
        tool = server.checked(name)
    server.routes[f"/{name}"] = (618, XML_BODY)

    with pytest.raises(lbt.ToolError) as err:
        lbt.fetch((tool,), tmp_path)

    message = str(err.value)
    assert name in message
    assert "618" in message
    assert "<?xml" in message  # what came back is shown
    assert list(tmp_path.iterdir()) == []
    assert server.hits[f"/{name}"] == 1  # one attempt, no retry


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        (XML_BODY, "not an ELF file"),
        (_elf(appimage=False), "no AppImage type-2 magic"),
        (_elf(appimage=True, fill=b"y"), "sha256"),
        (_elf(appimage=True)[:-1], "size"),
    ],
)
def test_a_pinned_tool_with_the_wrong_bytes_is_refused(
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


@pytest.mark.parametrize("pinned", [True, False], ids=["pinned", "continuous"])
def test_a_download_cut_short_is_a_clear_error_after_one_attempt(
    server: _Server, tmp_path: Path, pinned: bool
) -> None:
    body = _elf(appimage=True)
    tool = (
        server.tool("runtime-x86_64", body, appimage=True)
        if pinned
        else server.checked("runtime-x86_64")
    )
    tool = replace(tool, url=server.base + "/cut/rt")
    server.routes["/cut/rt"] = (200, body)

    with pytest.raises(lbt.ToolError, match="runtime-x86_64: GET .* failed"):
        lbt.fetch((tool,), tmp_path)
    assert server.hits["/cut/rt"] == 1
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("pinned", [True, False], ids=["pinned", "continuous"])
@pytest.mark.parametrize("status", [203, 206])
def test_only_http_200_is_accepted_even_when_the_bytes_verify(
    server: _Server, tmp_path: Path, status: int, pinned: bool
) -> None:
    body = _elf(appimage=not pinned)
    if pinned:
        tool = server.tool("AppRun-x86_64", body, appimage=False)
    else:
        tool = server.checked("AppRun-x86_64")
    server.routes["/AppRun-x86_64"] = (status, body)

    with pytest.raises(lbt.ToolError, match=f"returned HTTP {status}"):
        lbt.fetch((tool,), tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_a_continuous_tool_with_a_new_hash_is_accepted_and_its_hash_logged(
    server: _Server, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Upstream rebuilt it: any hash is fine if the type checks pass, and it is logged."""
    rebuilt = _elf(appimage=True, size=8192, fill=b"R")
    tool = server.checked("linuxdeploy-plugin-appimage.AppImage")
    server.routes["/linuxdeploy-plugin-appimage.AppImage"] = (200, rebuilt)

    report = lbt.fetch((tool,), tmp_path)

    placed = tmp_path / "linuxdeploy-plugin-appimage.AppImage"
    assert placed.read_bytes() == rebuilt
    assert placed.stat().st_mode & 0o111
    assert report == [
        f"linuxdeploy-plugin-appimage.AppImage: sha256 {hashlib.sha256(rebuilt).hexdigest()}, "
        f"8192 bytes, from {tool.url} (served by {server.base[7:]}) "
        "(type-checked, not hash-pinned)"
    ]
    assert server.hits["/linuxdeploy-plugin-appimage.AppImage"] == 1


@pytest.mark.parametrize(
    ("body", "size_range", "reason"),
    [
        (XML_BODY.ljust(4096, b" "), (1024, 10**6), "not an ELF file"),
        (_elf(appimage=False), (1024, 10**6), "no AppImage type-2 magic"),
        (_elf(appimage=True, size=2048), (4096, 10**6), "size 2048 bytes, expected 4096 to"),
        (_elf(appimage=True, size=8192), (1024, 4096), "size 8192 bytes, expected 1024 to 4096"),
    ],
)
def test_a_continuous_tool_that_fails_a_type_check_is_refused(
    server: _Server, tmp_path: Path, body: bytes, size_range: tuple[int, int], reason: str
) -> None:
    tool = server.checked("runtime-x86_64", size_range=size_range)
    server.routes["/runtime-x86_64"] = (200, body)

    with pytest.raises(lbt.ToolError, match=re.escape(reason)):
        lbt.fetch((tool,), tmp_path)
    assert list(tmp_path.iterdir()) == []
    assert server.hits["/runtime-x86_64"] == 1


def test_a_continuous_tool_without_a_content_length_is_refused(
    server: _Server, tmp_path: Path
) -> None:
    tool = replace(server.checked("runtime-x86_64"), url=server.base + "/nolen/rt")
    server.routes["/nolen/rt"] = (200, _elf(appimage=True))

    with pytest.raises(lbt.ToolError, match="no Content-Length for 4096 bytes received"):
        lbt.fetch((tool,), tmp_path)
    assert list(tmp_path.iterdir()) == []
    assert server.hits["/nolen/rt"] == 1


def test_a_continuous_tool_already_in_place_is_type_checked_and_logged(
    server: _Server, tmp_path: Path
) -> None:
    body = _elf(appimage=True)
    tool = server.checked("runtime-x86_64")
    (tmp_path / "runtime-x86_64").write_bytes(body)
    assert lbt.fetch((tool,), tmp_path) == [
        f"runtime-x86_64: sha256 {hashlib.sha256(body).hexdigest()}, 4096 bytes, "
        f"from {tmp_path / 'runtime-x86_64'}, already in place (type-checked, not hash-pinned)"
    ]

    (tmp_path / "runtime-x86_64").write_bytes(XML_BODY)
    with pytest.raises(lbt.ToolError, match="already there and fails its checks"):
        lbt.fetch((tool,), tmp_path)
    assert server.hits == {}


@pytest.mark.parametrize(
    "fields",
    [
        {"sha256": "0" * 64},  # no size
        {"size": 1},  # no hash
        {},  # neither
        {"sha256": "0" * 64, "size": 1, "size_range": (1, 2)},  # both kinds
        {"size": 1, "size_range": (1, 2)},
    ],
)
def test_a_tool_is_either_pinned_or_type_checked(fields: dict[str, object]) -> None:
    with pytest.raises(ValueError, match="sha256 and size, or size_range"):
        lbt.Tool(name="x", url="https://x", appimage=True, **fields)  # pyright: ignore[reportArgumentType]


def test_an_unreachable_host_is_a_clear_error(tmp_path: Path) -> None:
    tool = lbt.Tool(
        name="AppRun-x86_64",
        url="http://127.0.0.1:9/AppRun",
        appimage=False,
        sha256="0" * 64,
        size=1,
    )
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
    assert report == [
        f"AppRun-x86_64: sha256 {hashlib.sha256(apprun).hexdigest()}, {len(apprun)} bytes, "
        f"from {server.base}/AppRun-x86_64 (served by {server.base[7:]}) (pinned)",
        f"linuxdeploy-07333c6-x86_64.AppImage: sha256 {hashlib.sha256(linuxdeploy).hexdigest()}, "
        f"{len(linuxdeploy)} bytes, from {server.base}/linuxdeploy-07333c6-x86_64.AppImage "
        f"(served by {server.base[7:]}) (pinned)",
    ]


def test_a_verified_file_already_in_place_is_not_downloaded_again(
    server: _Server, tmp_path: Path
) -> None:
    body = _elf(appimage=False)
    tool = server.tool("AppRun-x86_64", body, appimage=False)
    (tmp_path / "AppRun-x86_64").write_bytes(body)

    assert "already in place (pinned)" in lbt.fetch((tool,), tmp_path)[0]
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
    with pytest.raises(lbt.ToolError, match="already there and fails its checks"):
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
    tools = tuple(
        server.tool(
            t.name,
            bodies[t.name],
            appimage=t.appimage,
            bundler_zeroes_magic=t.bundler_zeroes_magic,
        )
        if t.pinned
        else server.checked(t.name)
        for t in lbt.TOOLS
    )
    for name, body in bodies.items():
        server.routes[f"/{name}"] = (200, body)
    monkeypatch.setattr(lbt, "TOOLS", tools)
    env_file = tmp_path / "github_env"

    assert (
        lbt.main(["fetch", "--dest", str(tmp_path / "tauri"), "--github-env", str(env_file)]) == 0
    )
    assert env_file.read_text() == f"LDAI_RUNTIME_FILE={tmp_path / 'tauri' / 'runtime-x86_64'}\n"
    assert (tmp_path / "tauri" / "runtime-x86_64").read_bytes() == bodies["runtime-x86_64"]

    # The exported path reaches appimagetool through the plugin, and verify-build
    # expects exactly that path in the build log.
    def appimage_is_fine(appimage: Path) -> None:
        return None

    monkeypatch.setattr(lbt, "check_appimage", appimage_is_fine)
    exported = env_file.read_text().strip().removeprefix("LDAI_RUNTIME_FILE=")
    log = tmp_path / "build.log"
    log.write_text(_BUNDLING + f'{_LOGGED}{_TOOL} {_DIR} {_OUT} "--runtime-file" "{exported}"\n')
    verify = ["verify-build", "--log", str(log), "--appimage", "unused"]
    assert lbt.main([*verify, "--tools-dir", str(tmp_path / "tauri")]) == 0
    assert lbt.main([*verify, "--tools-dir", str(tmp_path / "elsewhere")]) == 1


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
# Where fetch put the runtime, in these logs.
_RUNTIME = Path("/c/runtime-x86_64")


def test_a_clean_build_log_passes() -> None:
    lbt.check_build_log(_BUNDLING + _TOOL_RUN, _RUNTIME)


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
        lbt.check_build_log(_BUNDLING + line + _TOOL_RUN, _RUNTIME)


def test_a_build_log_without_the_runtime_file_fails() -> None:
    with pytest.raises(lbt.ToolError, match="without --runtime-file"):
        lbt.check_build_log(
            _BUNDLING + _TOOL_RUN.replace(" --runtime-file /c/runtime-x86_64", ""), _RUNTIME
        )


@pytest.mark.parametrize("text", ["", "Finished release\n", _BUNDLING])
def test_an_empty_or_partial_build_log_fails(text: str) -> None:
    with pytest.raises(lbt.ToolError):
        lbt.check_build_log(text, _RUNTIME)


# The command as the AppImage plugin logs it: every argument in double quotes, the
# flag and its value as two arguments.
_LOGGED = "[appimage/stderr] Running command: "
_TOOL = "/tmp/appimage_extracted_x/usr/bin/appimagetool"
_DIR = '"/w/Coperceive.AppDir"'
_OUT = '"/w/Coperceive_0.1.2_amd64.AppImage"'
_FLAG = '"--runtime-file" "/c/runtime-x86_64"'
_STDOUT = "[appimage/stdout]"
# The plugin's empty stdout line, copied by linuxdeploy in the middle of the command.
# linuxdeploy writes a space after the tag; GitHub's log of run 47540041947 shows none.
_CUTS = (f"{_STDOUT}\n", f"{_STDOUT} \n")
# What follows the command in a real log.
_REST = (
    "[appimage/stderr]\n"
    f"{_STDOUT} /w/Coperceive.AppDir should be packaged as /w/Coperceive_0.1.2_amd64.AppImage\n"
    "[appimage/stderr] appimagetool, continuous build (git version 11d54c9)\n"
)
_NO_FLAG = "appimagetool ran without --runtime-file"
_WRONG = "appimagetool was not given the fetched runtime /c/runtime-x86_64 as --runtime-file"
_UNSPLIT = "cannot read the appimagetool command"
_CUT_SHORT = "cannot read a command in the build log"


def test_the_command_as_the_plugin_logs_it_passes() -> None:
    lbt.check_build_log(_BUNDLING + f"{_LOGGED}{_TOOL} {_DIR} {_OUT} {_FLAG}\n" + _REST, _RUNTIME)


@pytest.mark.parametrize("cut", _CUTS)
def test_the_command_of_run_47540041947_is_put_back_together(cut: str) -> None:
    """There the plugin's empty stdout line landed after the command's first argument."""
    wrapped = f"{_LOGGED}{_TOOL} {_DIR}{cut} {_OUT} {_FLAG}\n"
    lines = (wrapped + _REST).splitlines()
    assert lbt.logged_commands(lines) == [(lines[0], f" {_TOOL} {_DIR} {_OUT} {_FLAG}")]
    lbt.check_build_log(_BUNDLING + wrapped + _REST, _RUNTIME)


@pytest.mark.parametrize("cut", _CUTS)
@pytest.mark.parametrize(
    "pieces",
    [
        # Over two log lines: before the command, between two arguments, between the
        # flag and its value, inside the flag, and with only the line end left.
        ["", f"{_TOOL} {_DIR} {_OUT} {_FLAG}"],
        [f"{_TOOL} {_DIR} {_OUT}", f" {_FLAG}"],
        [f'{_TOOL} {_DIR} {_OUT} "--runtime-file"', ' "/c/runtime-x86_64"'],
        [f'{_TOOL} {_DIR} {_OUT} "--runtime-', 'file" "/c/runtime-x86_64"'],
        [f"{_TOOL} {_DIR} {_OUT} {_FLAG}", ""],
        # Over three log lines.
        [f"{_TOOL} {_DIR}", f" {_OUT}", f" {_FLAG}"],
        [_TOOL, f' {_DIR} {_OUT} "--runtime-file" "/c/runtime', '-x86_64"'],
    ],
)
def test_a_command_wrapped_over_two_or_three_lines_passes(pieces: list[str], cut: str) -> None:
    lbt.check_build_log(_BUNDLING + _LOGGED + cut.join(pieces) + "\n" + _REST, _RUNTIME)


@pytest.mark.parametrize(
    "between",
    [
        # What the other stream can write while the command is being copied: its earlier
        # line, that line and its empty line, and the empty line with a later line.
        f"{_STDOUT} Found appimagetool: {_TOOL}\n",
        f"{_STDOUT} Found appimagetool: {_TOOL}\n{_STDOUT} \n",
        f"{_STDOUT}\n{_STDOUT} /w/Coperceive.AppDir should be packaged as /w/C.AppImage\n",
    ],
)
def test_whole_lines_of_the_other_stream_inside_a_command_are_passed_over(between: str) -> None:
    wrapped = f"{_LOGGED}{_TOOL} {_DIR}{between} {_OUT} {_FLAG}\n"
    lines = (wrapped + _REST).splitlines()
    assert lbt.logged_commands(lines) == [(lines[0], f" {_TOOL} {_DIR} {_OUT} {_FLAG}")]
    lbt.check_build_log(_BUNDLING + wrapped + _REST, _RUNTIME)
    # The same log without the runtime, or with another one, still fails.
    for rest, error in (
        (f" {_OUT}", _NO_FLAG),
        (f' {_OUT} "--runtime-file" "/c/other-runtime"', _WRONG),
    ):
        bad = f"{_LOGGED}{_TOOL} {_DIR}{between}{rest}\n"
        with pytest.raises(lbt.ToolError, match=re.escape(error)):
            lbt.check_build_log(_BUNDLING + bad + _REST, _RUNTIME)


@pytest.mark.parametrize(
    ("arguments", "error"),
    [
        # No runtime given.
        (f"{_DIR} {_OUT}", _NO_FLAG),
        # Another file, however close its name.
        (f'{_DIR} {_OUT} "--runtime-file" "/c/other-runtime"', _WRONG),
        (f'{_DIR} {_OUT} "--runtime-file" "/c/runtime-x86_64.partial"', _WRONG),
        (f'{_DIR} {_OUT} "--runtime-file" "/tmp/c/runtime-x86_64"', _WRONG),
        # The flag without a value, and the path without the flag.
        (f'{_DIR} {_OUT} "--runtime-file"', _WRONG),
        (f'{_DIR} {_OUT} "/c/runtime-x86_64"', _NO_FLAG),
        # Given twice, once with another file.
        (f'{_DIR} {_OUT} {_FLAG} "--runtime-file" "/c/other-runtime"', _WRONG),
        (f'{_DIR} {_OUT} "--runtime-file" "/c/other-runtime" {_FLAG}', _WRONG),
        # The words are there, but not as the flag followed by its value.
        (f'{_DIR} {_OUT} "--runtime-file /c/runtime-x86_64"', _NO_FLAG),
        (f'{_DIR} {_OUT} "--runtime-file" {_DIR} "/c/runtime-x86_64"', _WRONG),
        (f'{_DIR} {_OUT} "--no-runtime-file" "/c/runtime-x86_64"', _NO_FLAG),
        (f"{_DIR} {_OUT} \\-\\-runtime-file /c/runtime-x86_64", _NO_FLAG),
        # Only the form the plugin writes is accepted: two arguments, never one with "=",
        # even next to a good one (appimagetool would take the later value).
        (f'{_DIR} {_OUT} "--runtime-file=/c/runtime-x86_64"', _WRONG),
        (f'{_DIR} {_OUT} {_FLAG} "--runtime-file=/c/other-runtime"', _WRONG),
        # A quote left open: the command cannot be split into arguments.
        (f'{_DIR} {_OUT} "--runtime-file" "/c/runtime-x86_64', _UNSPLIT),
    ],
)
def test_a_command_without_exactly_the_fetched_runtime_fails(arguments: str, error: str) -> None:
    with pytest.raises(lbt.ToolError, match=re.escape(error)):
        lbt.check_build_log(_BUNDLING + f"{_LOGGED}{_TOOL} {arguments}\n" + _REST, _RUNTIME)


@pytest.mark.parametrize(
    "command",
    [
        # Only double quotes group words, as the plugin writes them: an apostrophe, a
        # backslash and a "#" are ordinary characters.
        f"/home/o'brien/appimagetool {_DIR} {_OUT} {_FLAG}",
        f'{_TOOL} "/w/back\\" {_OUT} {_FLAG}',
        f'{_TOOL} "/w/#1 dir/Coperceive.AppDir" {_OUT} {_FLAG}',
    ],
)
def test_arguments_are_split_the_way_the_plugin_wrote_them(command: str) -> None:
    lbt.check_build_log(_BUNDLING + _LOGGED + command + "\n" + _REST, _RUNTIME)


@pytest.mark.parametrize("before", [True, False], ids=["before", "after"])
@pytest.mark.parametrize(
    "elsewhere",
    [
        # Another command's block.
        '[other/stderr] Running command: /x/othertool "--runtime-file" "/c/runtime-x86_64"\n',
        # appimagetool's own output, on its stream and on the other one.
        '[appimage/stderr] "--runtime-file" "/c/runtime-x86_64"\n',
        f'{_STDOUT} "--runtime-file" "/c/runtime-x86_64"\n',
        # An untagged line: it continues a command only when that command was cut.
        ' "--runtime-file" "/c/runtime-x86_64"\n',
    ],
)
def test_the_runtime_must_be_in_the_appimagetool_command_itself(
    elsewhere: str, before: bool
) -> None:
    command = f"{_LOGGED}{_TOOL} {_DIR} {_OUT}\n"
    text = elsewhere + command if before else command + elsewhere
    with pytest.raises(lbt.ToolError, match=_NO_FLAG):
        lbt.check_build_log(_BUNDLING + text + _REST, _RUNTIME)


def test_every_appimagetool_command_needs_the_runtime() -> None:
    good = f"{_LOGGED}{_TOOL} {_DIR} {_OUT} {_FLAG}\n"
    bad = f"{_LOGGED}{_TOOL} {_DIR} {_OUT}\n"
    lbt.check_build_log(_BUNDLING + good + good, _RUNTIME)
    for text in (good + bad, bad + good):
        with pytest.raises(lbt.ToolError, match=_NO_FLAG):
            lbt.check_build_log(_BUNDLING + text, _RUNTIME)


@pytest.mark.parametrize(
    "start",
    [
        # The check before this one looked at every log line with "Running command:" and
        # "appimagetool". Such a line is still checked when the name is not in the command
        # read from it: in the tag, or in the other stream's text after a cut.
        f"[appimagetool/stderr] Running command: /x/tool {_DIR} {_OUT}\n",
        f"{_LOGGED}/x/tool {_DIR}{_STDOUT} Found appimagetool: {_TOOL}\n {_OUT}\n",
    ],
)
def test_every_line_the_check_looked_at_before_is_still_checked(start: str) -> None:
    with pytest.raises(lbt.ToolError, match=_NO_FLAG):
        lbt.check_build_log(_BUNDLING + start + _REST, _RUNTIME)


@pytest.mark.parametrize(
    "after_the_cut",
    [
        # The log ends, or the other stream's lines are all that follows.
        "",
        f"{_STDOUT} more\n",
        # The command's own stream starts a new line, at once or after the other's lines.
        "[appimage/stderr]\n",
        f"[appimage/stderr] {_OUT} {_FLAG}\n",
        f"{_STDOUT} more\n[appimage/stderr] {_OUT} {_FLAG}\n",
        # A tag after spaces is still a tag, and another plugin's line is not passed over.
        f" [appimage/stderr] {_OUT} {_FLAG}\n",
        f"[gtk/stdout] x\n {_OUT} {_FLAG}\n",
        # A line that starts a command is never the rest of another one, nor passed over.
        f" {_OUT} Running command: x {_FLAG}\n",
        f"{_STDOUT} Running command: {_TOOL} {_DIR} {_OUT} {_FLAG}\n {_OUT} {_FLAG}\n",
    ],
)
def test_a_cut_command_that_is_not_continued_cannot_be_read(after_the_cut: str) -> None:
    cut = f"{_LOGGED}{_TOOL} {_DIR}{_STDOUT}\n"
    with pytest.raises(lbt.ToolError, match=_CUT_SHORT):
        lbt.check_build_log(_BUNDLING + cut + after_the_cut, _RUNTIME)


@pytest.mark.parametrize(
    "text",
    [
        # Found in review. A second appimagetool command, without the runtime, on the line
        # after a cut one, untagged and tagged after a space:
        f"{_LOGGED}{_TOOL} {_DIR} {_OUT} {_FLAG} {_STDOUT}\n"
        f'Running command: {_TOOL} "/w/B.AppDir" "/w/B.AppImage"\n',
        f"{_LOGGED}{_TOOL} {_DIR} {_OUT} {_FLAG}\n[x/stderr] Running command: foo[x/stdout]\n"
        f' {_LOGGED}{_TOOL} "/w/B.AppDir" "/w/B.AppImage"\n\n',
        # The runtime only in another tool's cut command, followed by appimagetool's:
        f"[other/stderr] Running command: /x/othertool {_FLAG} [other/stdout]\n"
        f'Running command: {_TOOL} "/w/B.AppDir" "/w/B.AppImage"\n',
        # A command cut by its own stream's tag, and two commands on one line:
        f"{_LOGGED}{_TOOL} {_DIR}[appimage/stderr] {_OUT} {_FLAG}\n",
        f"{_LOGGED}/x/othertool{_STDOUT} Running command: {_TOOL} {_DIR} {_OUT}\n {_FLAG}\n",
    ],
)
def test_one_command_never_swallows_another(text: str) -> None:
    with pytest.raises(lbt.ToolError, match=_CUT_SHORT):
        lbt.check_build_log(_BUNDLING + text, _RUNTIME)


def test_verify_build_expects_the_runtime_where_fetch_put_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    checked: list[Path] = []

    def appimage_is_fine(appimage: Path) -> None:
        checked.append(appimage)

    monkeypatch.setattr(lbt, "check_appimage", appimage_is_fine)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
    image = tmp_path / "Coperceive.AppImage"

    def verify(runtime: Path, *extra: str) -> int:
        log = tmp_path / "tauri-build.log"
        log.write_text(
            _BUNDLING + f'{_LOGGED}{_TOOL} {_DIR} {_OUT} "--runtime-file" "{runtime}"\n' + _REST
        )
        return lbt.main(["verify-build", "--log", str(log), "--appimage", str(image), *extra])

    # By default the bundler's cache, as for fetch.
    assert verify(tmp_path / "xdg" / "tauri" / "runtime-x86_64") == 0
    assert checked == [image]
    # With fetch's --dest, that folder.
    assert verify(tmp_path / "dest" / "runtime-x86_64", "--tools-dir", str(tmp_path / "dest")) == 0
    assert checked == [image, image]
    capsys.readouterr()
    # A runtime anywhere else is refused, before the AppImage is looked at.
    assert verify(tmp_path / "dest" / "runtime-x86_64") == 1
    assert "::error title=AppImage tools::appimagetool was not given the fetched runtime" in (
        capsys.readouterr().err
    )
    assert checked == [image, image]


def test_apprun_wrapped_must_be_the_pinned_apprun(tmp_path: Path) -> None:
    good = _elf(appimage=False)
    pin = lbt.Tool(
        name="AppRun-x86_64",
        url="https://x",
        appimage=False,
        sha256=hashlib.sha256(good).hexdigest(),
        size=len(good),
    )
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

    # AppRun is a tagged tool: its check is never relaxed to a type check.
    with pytest.raises(ValueError, match="not pinned"):
        lbt.check_apprun_wrapped(
            tmp_path / "target", replace(pin, sha256=None, size=None, size_range=(1, 10**6))
        )


def test_a_file_that_is_not_an_appimage_is_refused(tmp_path: Path) -> None:
    fake = tmp_path / "Coperceive.AppImage"
    fake.write_bytes(XML_BODY)
    with pytest.raises(lbt.ToolError, match="not an AppImage type-2 file"):
        lbt.check_appimage(fake)


# --- the pins ------------------------------------------------------------------


def test_tagged_tools_are_pinned_and_continuous_ones_type_checked() -> None:
    names = [t.name for t in lbt.TOOLS]
    assert names == [
        "AppRun-x86_64",
        "linuxdeploy-07333c6-x86_64.AppImage",
        "linuxdeploy-plugin-appimage.AppImage",
        "runtime-x86_64",
    ]
    assert [t.name for t in lbt.TOOLS if t.pinned] == names[:2]
    for tool in lbt.TOOLS:
        assert tool.url.startswith("https://github.com/"), tool.name
        # Only a release that is rebuilt in place goes without a hash pin.
        assert tool.pinned == ("/releases/download/continuous/" not in tool.url), tool.name
        if tool.pinned:
            assert re.fullmatch(r"[0-9a-f]{64}", tool.sha256 or ""), tool.name
            assert tool.size and tool.size > 0
        else:
            assert tool.size_range is not None
            low, high = tool.size_range
            # Far above an error page (run 46640294570's was 430 bytes), below a runaway.
            assert 64 * 1024 <= low < high <= 100 * lbt.MIB, tool.name
    # Sizes seen so far: when first pinned, and the plugin after the rebuild seen on 2026-12-01.
    seen = {
        "linuxdeploy-plugin-appimage.AppImage": (16_488_952, 16_529_912),
        "runtime-x86_64": (944_632,),
    }
    for tool in lbt.TOOLS:
        for size in seen.get(tool.name, ()):
            assert tool.size_range and tool.size_range[0] <= size <= tool.size_range[1]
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


@pytest.mark.parametrize(
    ("path", "start", "end"),
    [
        (CI_YML, "  desktop-linux:", "  desktop-windows:"),
        (RELEASE_YML, "  build-linux:", "  publish-release:"),
    ],
)
def test_fetch_and_verify_build_look_in_the_same_folder(path: Path, start: str, end: str) -> None:
    """verify-build expects the runtime where fetch put it. Both use the default folder;
    a job that gives fetch a --dest must give verify-build the same --tools-dir."""
    job = _job(path, start, end)
    _, fetch = _step(job, "Fetch pinned AppImage bundling tools")
    _, verify = _step(job, "Verify the AppImage was built with the pinned tools")
    assert "--dest" not in fetch
    assert "--tools-dir" not in verify
    assert "XDG_CACHE_HOME" not in job
