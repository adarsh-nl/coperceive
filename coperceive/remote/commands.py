# SPDX-License-Identifier: Apache-2.0
"""CLI commands for coperceive remote."""

from __future__ import annotations

import argparse
import json
import sys

from coperceive.remote.scan import (
    DEFAULT_DEPTH,
    DEFAULT_MAX_ENTRIES,
    DEFAULT_MAX_TOTAL,
    DEFAULT_TIMEOUT_S,
    MAX_DEPTH,
    MAX_TIMEOUT_S,
    ScanError,
    scan_tree,
)


def add_parser(
    sub: argparse._SubParsersAction[argparse.ArgumentParser],  # pyright: ignore[reportPrivateUsage]
) -> None:
    remote_parser = sub.add_parser(
        "remote",
        help="Manage remote coperceive serve sessions on Slurm clusters.",
        description=(
            "Manage remote coperceive serve sessions on Slurm clusters. A session's job "
            "holds a lease: it ends when the lease is COPERCEIVE_HEARTBEAT_TIMEOUT seconds "
            "old (default 600; 0 turns the lease off), or at its --time, whichever comes "
            "first. The served viewer renews the lease itself, at most every 10 s, while it "
            "answers authenticated /api requests; /api/health probes (remote status) do not "
            "count. An idle viewer is not renewed, so an abandoned job ends one lease after "
            "its last request. remote heartbeat renews it by hand."
        ),
    )
    remote_sub = remote_parser.add_subparsers(dest="remote_command", required=True)

    # remote start
    start_parser = remote_sub.add_parser("start", help="Submit and start a remote serve Slurm job.")
    start_parser.add_argument("--root", required=True, help="Data directory root to serve.")
    start_parser.add_argument(
        "--partition",
        required=True,
        help="Slurm partition chosen in the server profile (there is no product default).",
    )
    start_parser.add_argument(
        "--time",
        default=None,
        help="Slurm walltime from the server profile; omitted means the partition default.",
    )
    start_parser.add_argument(
        "--cpus",
        type=int,
        default=None,
        help="CPUs allocated, from the server profile; omitted means the cluster default.",
    )
    start_parser.add_argument(
        "--mem",
        default=None,
        help="Memory allocated, from the server profile; omitted means the cluster default.",
    )
    start_parser.add_argument(
        "--python",
        default=None,
        help="Python interpreter on the compute node from the server profile.",
    )
    start_parser.add_argument(
        "--static",
        default=None,
        help=(
            "Viewer page directory on the server (the desktop app uploads its "
            "built bundle to ~/.cache/coperceive/static/<app-version>)."
        ),
    )
    start_parser.add_argument(
        "--uuid", default=None, help="Explicit session UUID (auto-generated if omitted)."
    )
    start_parser.add_argument(
        "--sbatch-script", default=None, help="Path to remote_serve.sbatch script."
    )
    start_parser.add_argument(
        "--wait-timeout",
        type=int,
        default=45,
        help="Max seconds to wait on login node for RUNNING status (default: 45s).",
    )
    start_parser.add_argument(
        "--media-root",
        action="append",
        default=[],
        metavar="DIR",
        help="Additional media roots to allow. Repeatable.",
    )
    start_parser.set_defaults(func=_remote_start)

    # remote status
    status_parser = remote_sub.add_parser(
        "status", help="Get status and health of a remote session."
    )
    status_parser.add_argument("uuid", nargs="?", default=None, help="Session UUID.")
    status_parser.add_argument("--uuid", dest="opt_uuid", default=None, help="Session UUID.")
    status_parser.add_argument("--job-id", type=int, default=None, help="Slurm job ID.")
    status_parser.add_argument(
        "--health-timeout",
        type=float,
        default=3.0,
        help="Timeout in seconds for /api/health probe (default: 3.0).",
    )
    status_parser.set_defaults(func=_remote_status)

    # remote stop
    stop_parser = remote_sub.add_parser(
        "stop", help="Cancel and clean up a remote serve Slurm job."
    )
    stop_parser.add_argument("uuid", nargs="?", default=None, help="Session UUID.")
    stop_parser.add_argument("--uuid", dest="opt_uuid", default=None, help="Session UUID.")
    stop_parser.add_argument("--job-id", type=int, default=None, help="Slurm job ID.")
    stop_parser.set_defaults(func=_remote_stop)

    # remote token (read-only; used by the desktop app to reattach)
    token_parser = remote_sub.add_parser(
        "token", help="Print the running session's bearer token (desktop reattach only)."
    )
    token_parser.add_argument("--uuid", required=True, help="Session UUID.")
    token_parser.set_defaults(func=_remote_token)

    # remote list
    list_parser = remote_sub.add_parser(
        "list", help="List all active, pending, and orphan remote sessions."
    )
    list_parser.set_defaults(func=_remote_list)

    # remote heartbeat
    heartbeat_parser = remote_sub.add_parser(
        "heartbeat",
        help="Send heartbeat lease renewal for a remote session.",
        description=(
            "Renew a session's lease by hand. Not needed while the viewer is in use: the "
            "served viewer renews its own lease while it answers requests."
        ),
    )
    heartbeat_parser.add_argument("uuid", nargs="?", default=None, help="Session UUID.")
    heartbeat_parser.add_argument("--uuid", dest="opt_uuid", default=None, help="Session UUID.")
    heartbeat_parser.set_defaults(func=_remote_heartbeat)

    # remote scan
    scan_parser = remote_sub.add_parser(
        "scan",
        help="Describe the folders and coperceive scenes under a path (metadata only).",
    )
    scan_parser.add_argument(
        "--root", required=True, help="Data directory root that limits the scan."
    )
    scan_parser.add_argument("--path", required=True, help="Directory inside --root to describe.")
    scan_parser.add_argument(
        "--depth",
        type=int,
        default=DEFAULT_DEPTH,
        help=f"Folders below --path to inspect (default {DEFAULT_DEPTH}, max {MAX_DEPTH}).",
    )
    scan_parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_S,
        help=(
            f"Wall-clock seconds before returning partial results "
            f"(default {DEFAULT_TIMEOUT_S:g}, max {MAX_TIMEOUT_S:g})."
        ),
    )
    scan_parser.add_argument(
        "--max-entries",
        type=int,
        default=DEFAULT_MAX_ENTRIES,
        help=f"Entries read per directory (default {DEFAULT_MAX_ENTRIES}).",
    )
    scan_parser.add_argument(
        "--max-total",
        type=int,
        default=DEFAULT_MAX_TOTAL,
        help=f"Folders described in total (default {DEFAULT_MAX_TOTAL}).",
    )
    scan_parser.add_argument(
        "--shallow",
        action="store_true",
        help="List one level: --path's entries only, without listing or recognising its "
        "folders (their counts are unknown, 'counted': false). --depth is ignored.",
    )
    scan_parser.add_argument(
        "--progress-json",
        action="store_true",
        help="Print NDJSON progress lines (coperceive-progress-1) on stdout, the scan "
        "document last in a 'result' line (for the desktop app).",
    )
    scan_parser.set_defaults(func=_remote_scan)


def _remote_start(args: argparse.Namespace) -> None:
    from coperceive.remote.manager import start_session

    result = start_session(
        data_root=args.root,
        partition=args.partition,
        walltime=args.time,
        cpus=args.cpus,
        mem=args.mem,
        python=args.python,
        static_dir=args.static,
        session_uuid=args.uuid,
        sbatch_script=args.sbatch_script,
        wait_timeout=args.wait_timeout,
        media_roots=list(args.media_root),
    )
    print(json.dumps(result, indent=2))
    if result.get("status") == "error":
        sys.exit(1)


def _remote_status(args: argparse.Namespace) -> None:
    from coperceive.remote.manager import get_status

    uuid_val = args.uuid or args.opt_uuid
    result = get_status(
        session_uuid=uuid_val,
        job_id=args.job_id,
        health_timeout=args.health_timeout,
    )
    print(json.dumps(result, indent=2))
    if result.get("status") == "error":
        sys.exit(1)


def _remote_stop(args: argparse.Namespace) -> None:
    from coperceive.remote.manager import stop_session

    uuid_val = args.uuid or args.opt_uuid
    result = stop_session(
        session_uuid=uuid_val,
        job_id=args.job_id,
    )
    print(json.dumps(result, indent=2))
    if result.get("status") == "error":
        sys.exit(1)


def _remote_token(args: argparse.Namespace) -> None:
    from coperceive.remote.manager import get_session_token

    result = get_session_token(session_uuid=args.uuid)
    print(json.dumps(result, indent=2))
    if result.get("status") == "error":
        sys.exit(1)


def _remote_list(args: argparse.Namespace) -> None:
    from coperceive.remote.manager import list_sessions

    result = list_sessions()
    print(json.dumps(result, indent=2))


def _remote_heartbeat(args: argparse.Namespace) -> None:
    uuid_val = args.uuid or args.opt_uuid
    if not uuid_val:
        print(json.dumps({"status": "error", "error": "session uuid is required"}))
        sys.exit(1)
    from coperceive.remote.manager import record_heartbeat

    result = record_heartbeat(uuid_val)
    print(json.dumps(result, indent=2))
    if result.get("status") == "error":
        sys.exit(1)


def _remote_scan(args: argparse.Namespace) -> None:
    stream = None
    if args.progress_json:
        from coperceive.progress_json import ProgressStream

        stream = ProgressStream()
    if stream is not None:
        stream.started()
    try:
        result = scan_tree(
            root=args.root,
            path=args.path,
            depth=args.depth,
            timeout_s=args.timeout,
            max_entries=args.max_entries,
            max_total=args.max_total,
            shallow=args.shallow,
            progress=stream.emit if stream is not None else None,
        )
    except (ScanError, OSError) as exc:
        # Any OSError too, so stdout never ends without a result line (the app would
        # otherwise read the traceback on stderr as an SSH failure).
        if isinstance(exc, ScanError):
            reason = str(exc)
        else:
            reason = f"could not read {args.path}: {exc.strerror or exc}"
        error = {"status": "error", "error": reason}
        if stream is not None:
            stream.result(error)
        else:
            print(json.dumps(error, indent=2))
        sys.exit(1)
    if stream is not None:
        stream.result(result)
    else:
        print(json.dumps(result, indent=2))
    if result.get("status") == "error":
        sys.exit(1)
