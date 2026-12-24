# SPDX-License-Identifier: Apache-2.0
"""Helper scripts let the server pick and hold its port (ADR 0023).

``scripts/desktop/smoke_test.sh`` and ``scripts/bench/viewer_bench.py`` used to bind
port 0, close the socket and pass the number to ``coperceive serve``; another process
could take the port in between. They now start the server with ``--port 0 --port-file``
and read the port it reports. ``scripts/griffin/check_staged_scenes.py`` runs the server
inside its own process, so it binds the socket itself and serves on that socket.
(``scripts/desktop/remote_serve.sbatch`` is covered in ``test_remote_session_file.py``.)

The servers here are stand-ins, except in the two tests that say otherwise.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import uvicorn
from scripts.griffin import check_staged_scenes as check

REPO = Path(__file__).resolve().parents[1]
SMOKE = REPO / "scripts" / "desktop" / "smoke_test.sh"
BENCH = REPO / "scripts" / "bench" / "viewer_bench.py"

needs_bash = pytest.mark.skipif(
    os.name == "nt" or shutil.which("bash") is None, reason="needs bash"
)
needs_posix = pytest.mark.skipif(os.name == "nt", reason="the stand-in server is a shell script")

# A stand-in for the Python that starts `coperceive serve`. Every call's arguments are
# recorded; FAKE_SERVE_MODE says what the "server" does.
FAKE_PYTHON = """\
import json, os, sys, time
argv = sys.argv[1:]
with open(os.environ["FAKE_CALLS"], "a", encoding="utf-8") as out:
    out.write(json.dumps(argv) + "\\n")
if argv[:1] == ["--version"]:
    print("Python 3.0.0 (stand-in)")
    sys.exit(0)
if argv[:3] != ["-m", "coperceive", "serve"]:
    sys.exit(0)
mode = os.environ.get("FAKE_SERVE_MODE", "exit")
if mode == "exit":  # ends without a port report
    print("stand-in server: exiting without a report")
    sys.exit(7)
if mode == "report":  # as serve --port-file does: a complete file, renamed into place
    port_file = argv[argv.index("--port-file") + 1]
    with open(port_file + ".tmp", "w", encoding="ascii", newline="\\n") as out:
        out.write(os.environ["FAKE_PORT_REPORT"])
    os.replace(port_file + ".tmp", port_file)
time.sleep(120)  # "silent", or after a report: runs on until it is stopped
"""


def _write_exe(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


def _fake_python(folder: Path) -> Path:
    """An executable that runs FAKE_PYTHON with the real interpreter."""
    folder.mkdir(parents=True, exist_ok=True)
    program = folder / "fake_python.py"
    program.write_text(FAKE_PYTHON, encoding="utf-8")
    exe = folder / "python3"
    _write_exe(exe, f'#!/bin/sh\nexec "{sys.executable}" "{program}" "$@"\n')
    return exe


def _calls(path: Path) -> list[list[str]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _serve_call(calls: list[list[str]]) -> list[str]:
    serves = [call for call in calls if call[:3] == ["-m", "coperceive", "serve"]]
    assert len(serves) == 1, calls
    return serves[0]


# --- scripts/desktop/smoke_test.sh -------------------------------------------------


def _run_smoke(
    tmp_path: Path,
    mode: str,
    *,
    report: str = "",
    instant_sleep: bool = False,
    program_folder: bool = False,
    info_plist: bool = False,
) -> tuple[subprocess.CompletedProcess[str], list[list[str]]]:
    """Run the real smoke script against a stand-in app bundle.

    Every mode used here ends the script in its headless-server check, before it would
    start the app, so no app is needed. ``program_folder`` gives the stand-in the
    ``Contents/MacOS`` folder of a real bundle (and still no ``Info.plist``);
    ``info_plist`` gives it a ``Contents/Info.plist`` (and no ``Contents/MacOS``).
    """
    bundle = tmp_path / "Stand-in.app"
    _fake_python(bundle / "Contents" / "Resources" / "python" / "bin")
    if program_folder:
        (bundle / "Contents" / "MacOS").mkdir()
    if info_plist:
        (bundle / "Contents" / "Info.plist").write_text("<plist/>\n", encoding="utf-8")
    calls = tmp_path / "calls.jsonl"
    path = "/usr/bin:/bin"
    if instant_sleep:
        quick = tmp_path / "quickbin"
        quick.mkdir()
        _write_exe(quick / "sleep", "#!/bin/sh\nexit 0\n")
        path = f"{quick}:{path}"
    work = tmp_path / "work"
    work.mkdir()
    env = {
        "PATH": path,
        "HOME": str(tmp_path),
        "FAKE_CALLS": str(calls),
        "FAKE_SERVE_MODE": mode,
        "FAKE_PORT_REPORT": report,
    }
    done = subprocess.run(
        ["bash", str(SMOKE), str(bundle), str(tmp_path / "missing.dmg")],
        env=env,
        cwd=work,
        capture_output=True,
        text=True,
        errors="replace",
        timeout=120,
    )
    recorded = _calls(calls)
    # The script keeps its temp folder when it ends with an error; remove the one this
    # run made (the token file the server was given is in it).
    for call in recorded:
        if "--token-file" in call:
            folder = Path(call[call.index("--token-file") + 1]).parent
            if folder.name.startswith("coperceive-desktop-smoke-"):
                shutil.rmtree(folder, ignore_errors=True)
    return done, recorded


@needs_bash
def test_smoke_script_never_picks_a_port_itself(tmp_path: Path) -> None:
    done, calls = _run_smoke(tmp_path, "exit")

    assert done.returncode == 3, done.stdout + done.stderr
    assert "Sidecar process died prematurely" in done.stderr
    assert "stand-in server: exiting without a report" in done.stderr, "the log is shown"
    # Before: `python -c 'import socket; s.bind(("127.0.0.1", 0)); ...; s.close()'`.
    assert not [call for call in calls if "socket" in " ".join(call)], calls
    serve = _serve_call(calls)
    assert serve[serve.index("--port") + 1] == "0"
    port_file = Path(serve[serve.index("--port-file") + 1])
    assert port_file.name == "port.txt"
    assert port_file.parent.name.startswith("coperceive-desktop-smoke-")


@needs_bash
def test_smoke_script_gives_up_after_30_seconds_without_a_port_report(tmp_path: Path) -> None:
    # The server runs on but never reports. `sleep` is a stand-in that returns at once,
    # so the script's 60 waits of 0.5 s pass quickly; the message is the real one.
    done, calls = _run_smoke(tmp_path, "silent", instant_sleep=True)

    serve = _serve_call(calls)
    port_file = serve[serve.index("--port-file") + 1]
    assert done.returncode == 3, done.stdout + done.stderr
    assert f"did not report its port in {port_file} within 30 seconds" in done.stderr
    assert "Server is healthy!" not in done.stdout


@needs_bash
def test_smoke_script_fails_for_an_app_bundle_without_info_plist(tmp_path: Path) -> None:
    # A bundle with its program folder is a real one: without Info.plist macOS cannot hand
    # it a coperceive:// link, so the script stops before it starts anything.
    done, calls = _run_smoke(tmp_path, "exit", program_folder=True)

    assert done.returncode == 3, done.stdout + done.stderr
    assert "is an app bundle without Contents/Info.plist" in done.stderr, done.stderr
    assert "Rebuild the bundle with the Tauri bundler." in done.stderr
    assert "was not checked" not in done.stdout
    assert calls == [], "nothing ran after the check"


@needs_bash
@pytest.mark.skipif(
    Path("/usr/bin/plutil").exists(),
    reason="this machine has /usr/bin/plutil (macOS), and the test must not run the real tool",
)
def test_smoke_script_fails_for_an_app_bundle_when_plutil_is_missing(tmp_path: Path) -> None:
    # An Info.plist also makes a real bundle, so a machine without plutil cannot check it.
    done, calls = _run_smoke(tmp_path, "exit", info_plist=True)

    assert done.returncode == 3, done.stdout + done.stderr
    assert "Error: /usr/bin/plutil is missing" in done.stderr, done.stderr
    assert "Run this script on macOS." in done.stderr
    assert "was not checked" not in done.stdout
    assert calls == [], "nothing ran after the check"


@needs_bash
def test_smoke_script_says_it_skips_the_scheme_check_only_for_a_stand_in(tmp_path: Path) -> None:
    done, calls = _run_smoke(tmp_path, "exit")

    assert (
        "Not an app bundle (no Contents/MacOS and no Info.plist): the coperceive:// URL scheme"
        " was not checked"
    ) in done.stdout
    assert "Info.plist" not in done.stderr
    assert _serve_call(calls)[:3] == ["-m", "coperceive", "serve"], "the script went on"


def test_the_port_wait_in_the_smoke_script_is_30_seconds() -> None:
    # 60 checks, 0.5 s apart (the stand-in `sleep` above hides the real time).
    text = SMOKE.read_text(encoding="utf-8")
    wait = text[text.index("HEALTHY=0\nfor i in") : text.index('echo "Server is healthy!"')]
    assert "for i in {1..60}; do" in wait
    assert wait.count("sleep ") == 1 and "    sleep 0.5\n" in wait


@needs_bash
@pytest.mark.parametrize(
    "report", ["port=0\n", "port=65536\n", "port=12ab\n", "45123\n", "port=\n", "\n"]
)
def test_smoke_script_refuses_a_port_report_that_is_not_one_port(
    tmp_path: Path, report: str
) -> None:
    done, _ = _run_smoke(tmp_path, "report", report=report)

    assert done.returncode == 3, done.stdout + done.stderr
    assert "unreadable port report" in done.stderr
    assert "Sidecar reported port" not in done.stdout


@needs_bash
def test_smoke_script_uses_the_port_the_server_reports(tmp_path: Path) -> None:
    # A listener the test holds stands for "the port the server reported". Nothing
    # answers /api/health on it, so the script goes on to its 30 s health failure;
    # what matters here is which port it then asks.
    with socket.socket() as held:
        held.bind(("127.0.0.1", 0))
        port = int(held.getsockname()[1])
        done, calls = _run_smoke(tmp_path, "report", report=f"port={port}\n", instant_sleep=True)

    assert done.returncode == 3, done.stdout + done.stderr
    assert f"Sidecar reported port {port}" in done.stdout
    assert "Server failed to become healthy within 30 seconds" in done.stderr
    assert "did not report its port" not in done.stderr
    serve = _serve_call(calls)
    assert serve[serve.index("--port") + 1] == "0"


# --- scripts/bench/viewer_bench.py -------------------------------------------------


def _bench_module(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.setattr(sys, "path", [str(BENCH.parent), *sys.path])  # for bench_machine
    spec = importlib.util.spec_from_file_location("viewer_bench_port_report", BENCH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _stand_in_server(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mode: str, report: str = ""
) -> Path:
    """Make ``sys.executable`` the stand-in, so ``viewer_bench.Server`` starts it."""
    exe = _fake_python(tmp_path / "fakebin")
    calls = tmp_path / "calls.jsonl"
    monkeypatch.setenv("FAKE_CALLS", str(calls))
    monkeypatch.setenv("FAKE_SERVE_MODE", mode)
    monkeypatch.setenv("FAKE_PORT_REPORT", report)
    monkeypatch.setattr(sys, "executable", str(exe))
    return calls


@needs_posix
def test_bench_server_never_picks_a_port_itself(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bench = _bench_module(monkeypatch)
    calls = _stand_in_server(monkeypatch, tmp_path, "exit")
    log = tmp_path / "work dir" / "serve.log"
    log.parent.mkdir()

    with pytest.raises(RuntimeError, match="coperceive serve exited"):
        bench.Server(tmp_path, tmp_path, log)

    assert not hasattr(bench, "_free_port"), "the bind-close-reuse helper is gone"
    serve = _serve_call(_calls(calls))
    assert serve[serve.index("--port") + 1] == "0"
    port_file = Path(serve[serve.index("--port-file") + 1])
    # Absolute and beside the log: the server runs with another working directory.
    assert port_file == log.resolve().with_name("serve.log.port")


@needs_posix
def test_bench_server_gives_up_when_no_port_is_reported(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bench = _bench_module(monkeypatch)
    _stand_in_server(monkeypatch, tmp_path, "silent")
    log = tmp_path / "serve.log"
    started = time.monotonic()

    with pytest.raises(RuntimeError) as failure:
        bench.Server(tmp_path, tmp_path, log, wait_s=1.0)

    waited = time.monotonic() - started
    port_file = log.resolve().with_name("serve.log.port")
    assert f"did not report its port in {port_file} within 1 s" in str(failure.value)
    assert 1.0 <= waited < 30.0, waited


def test_the_bench_server_waits_60_seconds_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    import inspect

    bench = _bench_module(monkeypatch)
    assert inspect.signature(bench.Server.__init__).parameters["wait_s"].default == 60.0


@needs_posix
@pytest.mark.parametrize(
    "report", ["port=0\n", "port=65536\n", "port=12ab\n", "45123\n", "port=45123", "port=1\n\n"]
)
def test_bench_server_refuses_a_port_report_that_is_not_one_port(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, report: str
) -> None:
    bench = _bench_module(monkeypatch)
    _stand_in_server(monkeypatch, tmp_path, "report", report)

    with pytest.raises(RuntimeError, match="unreadable port report"):
        bench.Server(tmp_path, tmp_path, tmp_path / "serve.log", wait_s=20.0)


def test_bench_port_report_reader(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    bench = _bench_module(monkeypatch)
    report = tmp_path / "it's a $(report) `x` -dash ünï.port"
    assert bench._read_port_file(report) is None, "no report yet"
    for text, port in [("port=1\n", 1), ("port=8731\n", 8731), ("port=65535\n", 65535)]:
        report.write_text(text, encoding="ascii")
        assert bench._read_port_file(report) == port


def test_bench_server_serves_on_the_port_it_reports(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The real `coperceive serve`, in a folder whose name needs quoting.
    bench = _bench_module(monkeypatch)
    root = tmp_path / "data"
    (root / "probe").mkdir(parents=True)
    # serve refuses a root without a scene that has both markers; this is a start-up
    # probe, not a real scene (as in scripts/desktop/smoke_test.sh).
    (root / "probe" / "manifest.json").write_text('{"scene_id":"probe"}\n', encoding="utf-8")
    (root / "probe" / "COMPLETE.json").write_text("{}\n", encoding="utf-8")
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<html></html>\n", encoding="utf-8")
    work = tmp_path / "it's a $(work) `dir` -dash ünï"
    work.mkdir()
    log = work / "serve.log"

    server = bench.Server(root, static, log)
    try:
        port_file = log.resolve().with_name("serve.log.port")
        assert port_file.read_text(encoding="ascii") == f"port={server.port}\n"
        assert server.base == f"http://127.0.0.1:{server.port}"
        assert 1 <= server.port <= 65535
        assert bench._get(f"{server.base}/api/health", server.token, timeout=10) is not None
        # The server holds the port it reported: nobody else can bind it.
        with socket.socket() as other, pytest.raises(OSError):
            other.bind(("127.0.0.1", server.port))
    finally:
        server.close()
    assert sorted(path.name for path in work.iterdir()) == ["serve.log", "serve.log.port"]


# --- scripts/griffin/check_staged_scenes.py ----------------------------------------


async def _hello(scope: dict[str, Any], receive: Any, send: Any) -> None:
    """The smallest ASGI app: 200 "hello" to any HTTP request."""
    if scope["type"] == "lifespan":
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            elif message["type"] == "lifespan.shutdown":
                await send({"type": "lifespan.shutdown.complete"})
                return
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"hello"})


def test_staged_scene_check_serves_on_the_socket_it_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}
    real_run = uvicorn.Server.run

    def run(self: uvicorn.Server, sockets: list[socket.socket] | None = None) -> None:
        seen["sockets"] = sockets
        seen["open"] = sockets is not None and all(sock.fileno() != -1 for sock in sockets)
        real_run(self, sockets=sockets)

    monkeypatch.setattr(uvicorn.Server, "run", run)

    server, thread, sock = check.start_server(_hello)
    try:
        deadline = time.monotonic() + 30
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.05)
        assert server.started
        # Before: the port came from a socket that was bound and closed, and the
        # server bound the number again. Now the server gets the bound socket itself.
        assert not hasattr(check, "_free_port"), "the bind-close-reuse helper is gone"
        assert seen["sockets"] is not None and len(seen["sockets"]) == 1
        assert seen["sockets"][0] is sock, "the server must serve on the socket the script bound"
        assert seen["open"], "the socket was closed before the server got it"
        port = int(sock.getsockname()[1])
        assert sock.getsockname()[0] == "127.0.0.1"
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=10) as response:
            assert response.read() == b"hello"
        # The port is held the whole time: nobody else can bind it.
        with socket.socket() as other, pytest.raises(OSError):
            other.bind(("127.0.0.1", port))
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        sock.close()
    assert not thread.is_alive()
