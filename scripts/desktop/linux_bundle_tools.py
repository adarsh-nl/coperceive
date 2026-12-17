#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Pinned, verified AppImage bundling tools for the Linux desktop build.

``tauri build --bundles appimage`` fetches its tools from GitHub on first use and
writes whatever body comes back to its tool cache (``tauri-bundler`` 2.10.3,
``bundle/linux/appimage/linuxdeploy.rs``, ``prepare_tools``). Its HTTP client,
ureq 3, reports only 4xx and 5xx as errors. In CI run 46640294570 the AppRun
download got status 618 and a 430-byte XML body; the bundler saved it as AppRun,
and the AppImage shipped it as ``AppRun.wrapped``.

``fetch`` puts the files the bundler would download into its tool cache first.
Each one is downloaded once, with no retry, and accepted only on exactly HTTP 200
and the right ELF/AppImage magic. Beyond that there are two kinds of tool:

- **Pinned** (tagged releases: AppRun from ``apprun-old``, linuxdeploy
  ``07333c6``): the exact size and SHA-256.
- **Type-checked** (``continuous`` releases: the AppImage output plugin and the
  type-2 runtime): their upstreams rebuild these in place, so a hash pin breaks
  the build every time they do. Instead the response must carry a
  ``Content-Length`` equal to the bytes received, and the size must be within a
  sane range. The SHA-256, size and source URL of the file used are logged, so
  each build records what it got.

``prepare_tools`` skips a download when the file already exists. The runtime,
which the AppImage output plugin would also download, is passed through
``LDAI_RUNTIME_FILE`` (``--runtime-file``).

``verify-build`` checks the build afterwards: its log shows no tool download and
appimagetool was given the runtime ``fetch`` put in place (``--runtime-file``
with exactly that path), and the AppImage's ``AppRun.wrapped`` is the pinned
AppRun.

Updating: the bundler's own URLs and file names change with the Tauri CLI
(``PINNED_FOR_TAURI_CLI``); check its ``prepare_tools`` and update the tools
below in a reviewed PR. A pinned tool's ``sha256`` and ``size`` are GitHub's
release-asset digest and size.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import os
import re
import shlex
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

# web/package-lock.json's @tauri-apps/cli version these pins were taken for. It
# bundles tauri-bundler 2.10.3 (its User-Agent in the build log).
PINNED_FOR_TAURI_CLI = "2.12.3"

ELF_MAGIC = b"\x7fELF"
# AppImage type 2: "AI" and the type byte at offset 8 of the ELF header.
APPIMAGE_MAGIC = b"AI\x02"
APPIMAGE_MAGIC_OFFSET = 8

DOWNLOAD_TIMEOUT_S = 120


@dataclass(frozen=True)
class Tool:
    """One file the AppImage build would otherwise download.

    Either pinned (``sha256`` and ``size``) or type-checked (``size_range``).
    """

    name: str  # file name in the tool cache
    url: str
    appimage: bool  # ELF with the AppImage type-2 magic, not only ELF
    sha256: str | None = None
    size: int | None = None
    size_range: tuple[int, int] | None = None  # inclusive bytes, type-checked only
    # tauri-bundler zeroes the 3 magic bytes of its linuxdeploy copy after each
    # use (``dd ... seek=8 count=3``), so a cache that has been used once differs.
    bundler_zeroes_magic: bool = False

    def __post_init__(self) -> None:
        pinned = self.sha256 is not None and self.size is not None
        checked = self.sha256 is None and self.size is None and self.size_range is not None
        if pinned == checked or (pinned and self.size_range is not None):
            raise ValueError(f"{self.name}: give sha256 and size, or size_range, not both")

    @property
    def pinned(self) -> bool:
        return self.sha256 is not None


MIB = 1024 * 1024


TOOLS: tuple[Tool, ...] = (
    # Tagged releases: pinned.
    Tool(
        name="AppRun-x86_64",
        url="https://github.com/tauri-apps/binary-releases/releases/download/apprun-old/AppRun-x86_64",
        appimage=False,
        sha256="f30140a43a0a59e46db21bdefdf749b9e9f2c6946e92afabbacf98b8ae73fb4f",
        size=31552,
    ),
    Tool(
        name="linuxdeploy-07333c6-x86_64.AppImage",
        url="https://github.com/tauri-apps/binary-releases/releases/download/linuxdeploy-07333c6/linuxdeploy-x86_64.AppImage",
        appimage=True,
        sha256="36a2d7e274d12e1050d0e9ecfe11d339ed54720b2bec464c286d53f8b07f5c62",
        size=19810808,
        bundler_zeroes_magic=True,
    ),
    # ``continuous`` releases: type-checked. Each range is generous around the
    # sizes seen so far, and its floor is far above an error page (run
    # 46640294570's body was 430 bytes); the magic check is what refuses one.
    Tool(
        name="linuxdeploy-plugin-appimage.AppImage",
        url="https://github.com/linuxdeploy/linuxdeploy-plugin-appimage/releases/download/continuous/linuxdeploy-plugin-appimage-x86_64.AppImage",
        appimage=True,
        # 16,488,952 bytes when first pinned, 16,529,912 after the rebuild seen on
        # 2026-12-01: it bundles appimagetool.
        size_range=(1 * MIB, 100 * MIB),
    ),
    Tool(
        name="runtime-x86_64",
        url="https://github.com/AppImage/type2-runtime/releases/download/continuous/runtime-x86_64",
        appimage=True,
        # 944,632 bytes when first pinned: a small static ELF under 1 MiB, so its
        # floor is lower than the plugin's.
        size_range=(256 * 1024, 16 * MIB),
    ),
)

APPRUN = TOOLS[0]  # pinned: the after-build check compares AppRun.wrapped to it
RUNTIME = TOOLS[3]

# Lines that mean a bundling tool was downloaded during ``tauri build``.
_DOWNLOAD_LINES = (
    re.compile(r"Downloading\s+\[tauri_bundler"),
    re.compile(r"Downloading runtime file"),
)
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
# linuxdeploy tags each line a plugin writes with the plugin and the stream:
# "[appimage/stderr] ".
_STREAM_TAG = re.compile(r"\[[\w.+-]+/(?:stdout|stderr)\]")
_RUN = "Running command:"
_RUNTIME_FLAG = "--runtime-file"


class ToolError(Exception):
    """A bundling tool, or the build that used it, is not what is pinned."""


def default_tools_dir() -> Path:
    """Where tauri-bundler keeps its tools: ``dirs::cache_dir()/tauri`` on Linux."""
    xdg = os.environ.get("XDG_CACHE_HOME", "")
    base = Path(xdg) if xdg and os.path.isabs(xdg) else Path.home() / ".cache"
    return base / "tauri"


def _preview(data: bytes, limit: int = 160) -> str:
    text = data[:limit].decode("utf-8", errors="replace")
    return "".join(c if c.isprintable() else repr(c)[1:-1] for c in text)


def _where(url: str) -> str:
    """The URL without its query string (signed download URLs carry tokens)."""
    parts = urllib.parse.urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}{parts.path}"


def problems(tool: Tool, data: bytes) -> list[str]:
    """Every check ``data`` fails for ``tool``; empty when it passes them all."""
    found: list[str] = []
    if tool.size_range is not None:
        low, high = tool.size_range
        if not low <= len(data) <= high:
            found.append(f"size {len(data)} bytes, expected {low} to {high}")
    elif len(data) != tool.size:
        found.append(f"size {len(data)} bytes, expected {tool.size}")
    if not data.startswith(ELF_MAGIC):
        found.append("not an ELF file")
    elif tool.appimage and (
        data[APPIMAGE_MAGIC_OFFSET : APPIMAGE_MAGIC_OFFSET + len(APPIMAGE_MAGIC)] != APPIMAGE_MAGIC
    ):
        found.append("no AppImage type-2 magic at offset 8")
    digest = hashlib.sha256(data).hexdigest()
    if tool.pinned and digest != tool.sha256:
        found.append(f"sha256 {digest}, expected {tool.sha256}")
    return found


def _record(tool: Tool, data: bytes, source: str) -> str:
    """The log line for a file the build will use."""
    kind = "pinned" if tool.pinned else "type-checked, not hash-pinned"
    return (
        f"{tool.name}: sha256 {hashlib.sha256(data).hexdigest()}, {len(data)} bytes, "
        f"from {source} ({kind})"
    )


def _cached_problems(tool: Tool, data: bytes) -> list[str]:
    """As ``problems``, also accepting the bundler's own patch of its linuxdeploy copy."""
    end = APPIMAGE_MAGIC_OFFSET + len(APPIMAGE_MAGIC)
    if tool.bundler_zeroes_magic and data[APPIMAGE_MAGIC_OFFSET:end] == b"\0" * len(APPIMAGE_MAGIC):
        data = data[:APPIMAGE_MAGIC_OFFSET] + APPIMAGE_MAGIC + data[end:]
    return problems(tool, data)


def download(tool: Tool) -> tuple[bytes, str]:
    """One GET, no retry; the body and where it came from. Anything else is an error."""
    request = urllib.request.Request(tool.url, headers={"User-Agent": "coperceive-ci"})
    try:
        with urllib.request.urlopen(request, timeout=DOWNLOAD_TIMEOUT_S) as response:
            status = response.status
            final: str = response.url
            content_type = response.headers.get("Content-Type", "?")
            content_length = response.headers.get("Content-Length")
            data = response.read()
    except urllib.error.HTTPError as err:
        body = err.read() or b""
        raise ToolError(
            f"{tool.name}: GET {tool.url} returned HTTP {err.code} from "
            f"{_where(err.url or tool.url)} ({len(body)} bytes): {_preview(body)!r}"
        ) from err
    except (urllib.error.URLError, http.client.HTTPException, OSError) as err:
        raise ToolError(f"{tool.name}: GET {tool.url} failed: {err}") from err
    if status != 200:
        raise ToolError(
            f"{tool.name}: GET {tool.url} returned HTTP {status} from {_where(final)} "
            f"({content_type}, {len(data)} bytes): {_preview(data)!r}"
        )
    found = problems(tool, data)
    if not tool.pinned and content_length != str(len(data)):
        got = "no Content-Length" if content_length is None else f"Content-Length {content_length}"
        found.insert(0, f"{got} for {len(data)} bytes received")
    if found:
        raise ToolError(
            f"{tool.name}: GET {tool.url} returned HTTP 200 from {_where(final)} "
            f"({content_type}), but {'; '.join(found)}. First bytes: {_preview(data)!r}"
        )
    return data, f"{tool.url} (served by {urllib.parse.urlsplit(final).netloc})"


def fetch(tools: tuple[Tool, ...], dest: Path) -> list[str]:
    """Place each verified tool in ``dest``; return one log line per tool."""
    dest.mkdir(parents=True, exist_ok=True)
    report: list[str] = []
    for tool in tools:
        path = dest / tool.name
        if path.exists():
            data = path.read_bytes()
            found = _cached_problems(tool, data)
            if found:
                raise ToolError(
                    f"{tool.name}: {path} is already there and fails its checks "
                    f"({'; '.join(found)}). The bundler would use it as it is. Remove it."
                )
            report.append(_record(tool, data, f"{path}, already in place"))
            continue
        data, source = download(tool)
        partial = path.with_name(path.name + ".partial")
        partial.write_bytes(data)
        partial.chmod(0o755)
        os.replace(partial, path)
        report.append(_record(tool, data, source))
    return report


def logged_commands(lines: list[str]) -> list[tuple[str, str]]:
    """Each "Running command:" in a linuxdeploy log, put back together.

    Returns, per command, the log line it starts on and the command itself.

    linuxdeploy copies a plugin's stdout and stderr into its own output as the bytes
    arrive, and tags the start of each stream's lines (linuxdeploy 07333c6,
    ``src/plugin/plugin_process_handler.cpp``). The AppImage plugin writes the
    command to stderr a piece at a time and then an empty line to stdout
    (``src/main.cpp``). linuxdeploy can copy a stdout line before the rest of the
    command: its tag then lands in the middle of the command, and the rest follows on
    a later line with no tag. From CI run 47540041947, paths shortened::

        [appimage/stderr] Running command: /x/appimagetool "/w/App.AppDir"[appimage/stdout]
         "/w/App.AppImage" "--runtime-file" "/c/runtime-x86_64"
        [appimage/stderr]

    So a command is read the way its stream wrote it:

    - It is the text after "Running command:", up to a tag of the other stream.
    - A line that is not cut by such a tag is a whole command. Nothing after it is
      added to it.
    - After a cut, the rest of that line and any whole lines that start with the same
      tag are the other stream's (it writes whole lines). They are passed over. The
      next line must then have no tag at its start: it is the rest of the command.
    - Anything else cannot be read, and that is an error: the log ends, a line with
      another tag follows, the command is cut by its own stream's tag, or a line that
      would be passed over or added holds a "Running command:" of its own. The check
      does not guess, never looks for an argument outside the command, and never lets
      one command take in another.
    """
    commands: list[tuple[str, str]] = []
    index = 0
    while index < len(lines):
        first = lines[index]
        index += 1
        at = first.find(_RUN)
        if at == -1:
            continue
        own_tag = _STREAM_TAG.findall(first, 0, at)[-1:]  # the last tag before the command
        piece = first[at + len(_RUN) :]
        command = ""
        while True:
            cut = _STREAM_TAG.search(piece)
            if cut is None:
                command += piece
                break
            command += piece[: cut.start()]
            other = cut.group()
            readable = other not in own_tag and _RUN not in piece[cut.end() :]
            while readable and index < len(lines) and lines[index].lstrip().startswith(other):
                readable = _RUN not in lines[index]
                index += 1
            if (
                not readable
                or index == len(lines)
                or _STREAM_TAG.match(lines[index].lstrip())
                or _RUN in lines[index]
            ):
                raise ToolError(
                    f"cannot read a command in the build log: it is cut by {other} and "
                    f"what follows is not the rest of it: {first.strip()}"
                )
            piece = lines[index]
            index += 1
        commands.append((first, command))
    return commands


def runtime_file_arguments(command: str) -> list[str | None]:
    """The value of each ``--runtime-file`` in a logged command; None where it has none.

    The plugin logs the program and then each argument in double quotes, with nothing
    escaped, the flag and its value as two arguments. So only double quotes group
    words here: a backslash, an apostrophe and "#" are ordinary characters. The
    one-argument form ``--runtime-file=...`` is not what the plugin writes; it counts
    as given, with no value this check accepts.
    """
    words = shlex.shlex(command, posix=True)
    words.whitespace_split = True
    words.quotes = '"'
    words.escape = ""
    words.commenters = ""
    try:
        argv = list(words)
    except ValueError as err:
        raise ToolError(
            f"cannot read the appimagetool command in the build log ({err}): {command.strip()}"
        ) from err
    given: list[str | None] = []
    for at, argument in enumerate(argv):
        if argument == _RUNTIME_FLAG:
            given.append(argv[at + 1] if at + 1 < len(argv) else None)
        elif argument.startswith(_RUNTIME_FLAG + "="):
            given.append(None)
    return given


def check_build_log(text: str, runtime_file: Path) -> None:
    """The build downloaded no bundling tool and gave appimagetool ``runtime_file``.

    ``runtime_file`` is the runtime ``fetch`` put in place. Every appimagetool
    command in the log must name exactly that path as its ``--runtime-file``.
    """
    lines = [_ANSI.sub("", line) for line in text.splitlines()]
    if not any("tauri_bundler::bundle::linux::appimage" in line for line in lines):
        raise ToolError("the build log has no AppImage bundling in it; was it captured?")
    downloads = [line.strip() for line in lines if any(p.search(line) for p in _DOWNLOAD_LINES)]
    if downloads:
        raise ToolError(
            "the build downloaded a bundling tool instead of using the pinned one:\n  "
            + "\n  ".join(downloads)
        )
    # Chosen as before this parser existed (the starting line names appimagetool), and
    # also when the name only shows once the command is put back together.
    runs = [
        command
        for first_line, command in logged_commands(lines)
        if "appimagetool" in first_line or "appimagetool" in command
    ]
    if not runs:
        raise ToolError("the build log does not show the appimagetool command")
    expected = str(runtime_file)
    for command in runs:
        given = runtime_file_arguments(command)
        if not given:
            raise ToolError(
                "appimagetool ran without --runtime-file (LDAI_RUNTIME_FILE not set?): "
                + command.strip()
            )
        if any(value != expected for value in given):
            raise ToolError(
                f"appimagetool was not given the fetched runtime {expected} as "
                f"--runtime-file: {command.strip()}"
            )


def check_apprun_wrapped(path: Path, expected: Tool = APPRUN) -> None:
    """The AppImage's ``AppRun.wrapped`` is the pinned AppRun, byte for byte."""
    if not expected.pinned:
        raise ValueError(f"{expected.name} is not pinned; AppRun.wrapped needs a pin")
    if path.is_symlink() or not path.is_file():
        raise ToolError(f"AppRun.wrapped is missing or not a regular file: {path}")
    found = problems(expected, path.read_bytes())
    if found:
        raise ToolError(
            f"AppRun.wrapped in the AppImage is not the pinned {expected.name}: "
            f"{'; '.join(found)}. First bytes: {_preview(path.read_bytes())!r}"
        )


def check_appimage(appimage: Path) -> None:
    """Extract ``AppRun.wrapped`` from the built AppImage and check it."""
    with appimage.open("rb") as image:
        head = image.read(APPIMAGE_MAGIC_OFFSET + len(APPIMAGE_MAGIC))
    if not head.startswith(ELF_MAGIC) or head[APPIMAGE_MAGIC_OFFSET:] != APPIMAGE_MAGIC:
        raise ToolError(f"{appimage} is not an AppImage type-2 file")
    env = {k: v for k, v in os.environ.items() if k != "APPIMAGE_EXTRACT_AND_RUN"}
    with tempfile.TemporaryDirectory() as work:
        result = subprocess.run(
            [str(appimage.resolve()), "--appimage-extract", "AppRun.wrapped"],
            cwd=work,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if result.returncode != 0:
            raise ToolError(
                f"extracting AppRun.wrapped from {appimage} failed "
                f"(exit {result.returncode}): {result.stderr.strip()[:400]}"
            )
        check_apprun_wrapped(Path(work) / "squashfs-root" / "AppRun.wrapped")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Pinned, verified AppImage bundling tools for the Linux build."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    fetch_cmd = sub.add_parser("fetch", help="place the pinned tools in the bundler's cache")
    fetch_cmd.add_argument("--dest", type=Path, default=None)
    fetch_cmd.add_argument(
        "--github-env",
        type=Path,
        default=None,
        help="append LDAI_RUNTIME_FILE to this file (pass $GITHUB_ENV)",
    )
    verify_cmd = sub.add_parser("verify-build", help="check a finished AppImage build")
    verify_cmd.add_argument("--log", type=Path, required=True)
    verify_cmd.add_argument("--appimage", type=Path, required=True)
    verify_cmd.add_argument(
        "--tools-dir",
        type=Path,
        default=None,
        help="where fetch put the tools (its --dest; default: the bundler's cache, as for fetch)",
    )
    args = parser.parse_args(argv)

    try:
        if args.command == "fetch":
            dest = args.dest or default_tools_dir()
            for line in fetch(TOOLS, dest):
                print(line)
            if args.github_env is not None:
                with args.github_env.open("a", encoding="utf-8") as env_file:
                    env_file.write(f"LDAI_RUNTIME_FILE={dest / RUNTIME.name}\n")
            print(f"Pinned AppImage tools ready in {dest}")
        else:
            # The same path fetch exported as LDAI_RUNTIME_FILE.
            runtime_file = (args.tools_dir or default_tools_dir()) / RUNTIME.name
            check_build_log(args.log.read_text(encoding="utf-8", errors="replace"), runtime_file)
            check_appimage(args.appimage)
            print(f"{args.appimage}: built with the pinned tools; AppRun.wrapped verified")
    except ToolError as err:
        print(f"::error title=AppImage tools::{err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
