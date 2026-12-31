# SPDX-License-Identifier: Apache-2.0
"""Process entry used by ``coperceive serve``."""

from __future__ import annotations

import contextlib
import os
import socket
import tempfile
from pathlib import Path

import uvicorn

from coperceive.app.lease import ViewerLease
from coperceive.app.server import create_app
from coperceive.ros2.live import LiveSession


def _bind(host: str, port: int) -> socket.socket:
    """A listening TCP socket on ``host``:``port``; port 0 is a port the system picks."""
    sock = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_STREAM)
    try:
        exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
        if exclusive is not None:
            # Windows: no other process may bind this port while this socket is open.
            sock.setsockopt(socket.SOL_SOCKET, exclusive, 1)
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, port))
        sock.listen()
    except OSError:
        sock.close()
        raise
    return sock


def _write_port_file(path: Path, port: int) -> None:
    """Write the one line ``port=<n>`` so that a reader sees all of it or no file.

    The line goes to a new file in the same directory (created exclusively, mode
    0600, so never through a symbolic link) and that file is renamed onto ``path``.
    """
    descriptor, temporary = tempfile.mkstemp(prefix=f"{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="ascii", newline="\n") as handle:
            handle.write(f"port={port}\n")
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


def run(
    *,
    host: str,
    port: int,
    root: str,
    token: str | None,
    root_path: str,
    maps: str | None = None,
    predictions: str | None = None,
    static: str | None = None,
    media_roots: tuple[str, ...] = (),
    allow_origin: str | None = None,
    remote_stream_argv: list[str] | None = None,
    remote_cache_dir: str | None = None,
    remote_cache_bytes: int | None = None,
    bundle_info: str | None = None,
    heartbeat_file: str | None = None,
    port_file: str | None = None,
    live: LiveSession | None = None,
) -> None:
    remote = None
    if remote_stream_argv:
        # A cluster dataset viewed over SSH: `root` is the local mirror.
        from coperceive.remote_view.client import StreamClient
        from coperceive.remote_view.scenes import DEFAULT_CACHE_BYTES, DiskCache, RemoteScenes

        cache = DiskCache(
            Path(remote_cache_dir or Path(root) / ".cache"),
            DEFAULT_CACHE_BYTES if remote_cache_bytes is None else remote_cache_bytes,
        )
        remote = RemoteScenes(StreamClient(remote_stream_argv), Path(root), cache)
    app = create_app(
        root=Path(root),
        token=token,
        root_path=root_path,
        maps=maps,
        predictions=predictions,
        static=static,
        media_roots=media_roots,
        allow_origin=allow_origin,
        remote=remote,
        # Without a token, only this machine's loopback names on this port may
        # reach the app: a DNS-rebinding page keeps its own Host header.
        loopback_port=port if token is None else None,
        bundle_info=bundle_info,
        # The viewer job's lease (remote_serve.sbatch), renewed while in use.
        lease=None if heartbeat_file is None else ViewerLease(heartbeat_file),
        # The converted topics of `coperceive ros2 live`, which starts this server itself.
        live=live,
        # An address that other computers can reach: the app then takes no folder from a page.
        network=host not in ("127.0.0.1", "localhost", "::1"),
    )
    if port_file is None:
        uvicorn.run(app, host=host, port=port, root_path=root_path)
        return
    # The caller starts this server on port 0 and reads the port from the file. The
    # socket bound here is the one the server serves on, and it is never closed in
    # between: no other process can take the port after it was chosen.
    sock = _bind(host, port)
    try:
        _write_port_file(Path(port_file), int(sock.getsockname()[1]))
        server = uvicorn.Server(uvicorn.Config(app, host=host, port=port, root_path=root_path))
        with contextlib.suppress(KeyboardInterrupt):
            server.run(sockets=[sock])
    finally:
        sock.close()
    if not server.started:
        # As uvicorn.run does for a server that did not start.
        raise SystemExit(3)


if __name__ == "__main__":
    from coperceive.cli import main

    main()
