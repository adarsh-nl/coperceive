# SPDX-License-Identifier: Apache-2.0
"""``coperceive ros2 convert`` (a recorded ROS 2 bag to one scene, without installing ROS 2)
and ``coperceive ros2 live`` (the topics of a running ROS 2 system, through the user's own
rclpy, served on this machine's loopback address by the app's server).

Only argparse and decimal are imported here; the reader, the decoder, the scene writer,
rclpy and the server are imported when a command runs.
"""

from __future__ import annotations

import argparse
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any


def _seconds(text: str) -> Decimal:
    try:
        return Decimal(text)
    except InvalidOperation:
        raise argparse.ArgumentTypeError(f"{text!a} is not a number of seconds") from None


def add_parser(sub: Any) -> None:
    ros2 = sub.add_parser(
        "ros2",
        help="Convert a recorded ROS 2 bag to a scene (no ROS 2 installation needed), or serve "
        "the topics of a running ROS 2 system on this machine.",
    )
    commands = ros2.add_subparsers(dest="ros2_command", required=True)
    convert = commands.add_parser(
        "convert",
        help="Write one scene from the poses, point clouds, camera images and detected boxes of "
        "a rosbag2 SQLite recording.",
    )
    convert.add_argument(
        "bag",
        help="The recording: one .db3 file, or the rosbag2 folder that holds it. It is "
        "opened read-only. MCAP recordings are not read.",
    )
    convert.add_argument(
        "--config",
        required=True,
        help="Topic configuration (YAML): which topic is which agent's pose, sensor or boxes. "
        "See docs/guides/ros2-recordings.md.",
    )
    convert.add_argument(
        "--out",
        required=True,
        help="The scene folder to write; its name becomes the scene's id. It must be new or "
        "empty, and outside the recording's folder.",
    )
    convert.add_argument(
        "--start",
        type=_seconds,
        metavar="SECONDS",
        help="Read only messages received this many seconds or more after the recording's "
        "first message (the recording's receive time). Default: from the first message.",
    )
    convert.add_argument(
        "--end",
        type=_seconds,
        metavar="SECONDS",
        help="Read only messages received less than this many seconds after the recording's "
        "first message. Default: to the last message.",
    )
    convert.add_argument(
        "--run",
        default=None,
        metavar="RUN_ID",
        help="The predictions run that gets the boxes of detections topics, in the folder "
        "predictions beside the scene (default ros2-detections). A detector's boxes are never "
        "written as ground truth; a topic marked ground_truth: true in the configuration "
        "becomes the scene's annotations instead.",
    )
    convert.set_defaults(func=convert_command)
    live = commands.add_parser(
        "live",
        help="Subscribe to the topics of a running ROS 2 system with your own ROS 2 Python "
        "client (rclpy) and serve what they carry, converted as ros2 convert converts it, "
        "on 127.0.0.1 only: the page at that address shows poses, point clouds and detected "
        "boxes as they arrive, and can record them, with the camera images, into a new scene and "
        "its predictions run. Stops with Ctrl-C.",
    )
    live.add_argument(
        "--config",
        required=True,
        help="Topic configuration (YAML), the same file as for ros2 convert. See "
        "docs/guides/ros2-recordings.md.",
    )
    live.add_argument(
        "--root",
        required=True,
        help="The folder of scenes the server also serves, as coperceive serve --root. It "
        "may hold no scene yet. Record, in the page, writes its new scenes there, and a "
        "detector's boxes into a predictions run in the folder predictions beside them.",
    )
    live.add_argument(
        "--port",
        type=int,
        default=8731,
        help="The port on 127.0.0.1 to serve on (default 8731; 0: a free port the system "
        "picks, reported with --port-file).",
    )
    live.add_argument(
        "--port-file",
        default=None,
        metavar="PATH",
        help="Write the port the server listens on to this file, as the one line port=<n>, "
        "as coperceive serve --port-file does. The folder must exist.",
    )
    live.add_argument(
        "--token-file",
        default=None,
        metavar="PATH",
        help="A file holding the bearer token every /api request must then carry: a regular "
        "file you own, mode 0600 or 0400. COPERCEIVE_TOKEN is read when this is not given. "
        "Without a token only requests to 127.0.0.1, localhost or [::1] on the server's "
        "port are answered.",
    )
    live.set_defaults(func=live_command)


def convert_command(args: argparse.Namespace) -> None:
    from coperceive.ros2.bag import BagError
    from coperceive.ros2.config import ConfigError, load_config
    from coperceive.ros2.convert import ConvertError, Window, convert, format_report
    from coperceive.ros2.detections import DetectionError

    try:
        window = None
        if args.start is not None or args.end is not None:
            window = Window(args.start or Decimal(0), args.end)
        config = load_config(Path(args.config))
        report = convert(Path(args.bag), config, Path(args.out), window, args.run)
    except (BagError, ConfigError, ConvertError, DetectionError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1) from None
    print(format_report(report))
    print(f"wrote {args.out}")


LIVE_HOST = "127.0.0.1"  # the live server is never bound to another address


def live_command(args: argparse.Namespace) -> None:
    from coperceive.cli import resolve_token
    from coperceive.ros2.config import ConfigError, load_config
    from coperceive.ros2.live import LiveError, LiveSession, Provider, load_rclpy

    try:
        config = load_config(Path(args.config))
    except ConfigError as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1) from None
    root = Path(args.root)
    if not root.is_dir():
        print(
            f"--root {root} is not a folder. Give the folder of scenes the server serves; it "
            "may be empty.",
            file=sys.stderr,
        )
        raise SystemExit(2)
    if args.port_file is not None and not Path(args.port_file).parent.is_dir():
        print(f"--port-file {args.port_file}: its folder does not exist.", file=sys.stderr)
        raise SystemExit(2)
    token = resolve_token(args)
    from coperceive.app.serve import run

    session = LiveSession(config)
    try:
        provider = Provider(load_rclpy(), session)
        provider.start()
    except LiveError as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1) from None
    print(
        f"ROS 2 live: waiting for the topics {', '.join(session.topics)}. Open the address "
        "below in a browser on this computer, then its viewer, to see them (127.0.0.1 only). "
        "Stop with Ctrl-C.",
        file=sys.stderr,
    )
    provider.start_thread()
    try:
        run(
            host=LIVE_HOST,
            port=args.port,
            root=str(root),
            token=token,
            root_path="",
            port_file=args.port_file,
            live=session,
        )
    finally:
        provider.stop()
        if session.unsaved is not None:
            print(
                f"The recording {session.unsaved} was not saved: the session ended first, and "
                "what it held is gone. Save a recording in the page before you stop the session.",
                file=sys.stderr,
            )
