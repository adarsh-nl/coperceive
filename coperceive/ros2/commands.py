# SPDX-License-Identifier: Apache-2.0
"""``coperceive ros2 convert``: a recorded ROS 2 bag to one scene, without installing ROS 2.

Only argparse and decimal are imported here; the reader, the decoder and the scene writer
are imported when the command runs.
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
        "ros2", help="Convert a recorded ROS 2 bag to a scene (no ROS 2 installation needed)."
    )
    commands = ros2.add_subparsers(dest="ros2_command", required=True)
    convert = commands.add_parser(
        "convert",
        help="Write one scene from the poses, point clouds and camera images of a rosbag2 "
        "SQLite recording.",
    )
    convert.add_argument(
        "bag",
        help="The recording: one .db3 file, or the rosbag2 folder that holds it. It is "
        "opened read-only. MCAP recordings are not read.",
    )
    convert.add_argument(
        "--config",
        required=True,
        help="Topic configuration (YAML): which topic is which agent's pose or point cloud. "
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
    convert.set_defaults(func=convert_command)


def convert_command(args: argparse.Namespace) -> None:
    from coperceive.ros2.bag import BagError
    from coperceive.ros2.config import ConfigError, load_config
    from coperceive.ros2.convert import ConvertError, Window, convert, format_report

    try:
        window = None
        if args.start is not None or args.end is not None:
            window = Window(args.start or Decimal(0), args.end)
        config = load_config(Path(args.config))
        report = convert(Path(args.bag), config, Path(args.out), window)
    except (BagError, ConfigError, ConvertError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1) from None
    print(format_report(report))
    print(f"wrote {args.out}")
