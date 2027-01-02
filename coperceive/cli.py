# SPDX-License-Identifier: Apache-2.0
"""Command line for coperceive."""

from __future__ import annotations

import argparse
import json
import os
import stat
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from coperceive.bundle import BundleExportRequest
    from coperceive.hdmap.store import HdMap
    from coperceive.model import Scene

_LOOPBACK = {"127.0.0.1", "localhost", "::1"}

# The commands that live in their own modules, in the order their parsers are added. Each
# module is imported only when its command runs (or for help and the generated CLI docs):
# between them they pull in numpy, pyarrow and PyYAML, which the desktop app's login-node
# commands (``dataset``, ``remote scan``, ``capabilities``, ``--version``) do not need, and
# which took tens of seconds to import on a busy login node. ``tests/test_lazy_imports.py``
# checks this table against the parsers the modules add.
_COMMAND_MODULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("coperceive.hdmap.commands", ("maps",)),
    ("coperceive.adapters.commands", ("adapters",)),
    ("coperceive.evaluation.commands", ("predictions", "eval")),
    ("coperceive.models.commands", ("model",)),
    ("coperceive.models.experiment_commands", ("experiment",)),
    ("coperceive.patches.commands", ("patches",)),
    ("coperceive.remote.commands", ("remote",)),
    ("coperceive.repro.commands", ("repro",)),
    ("coperceive.robustness.commands", ("robustness",)),
    ("coperceive.search.commands", ("scenes",)),
    ("coperceive.disagreement", ("disagreement",)),
    ("coperceive.ros2.commands", ("ros2",)),
    ("coperceive.cluster_update", ("cluster",)),
)
_ALL_MODULES = tuple(module for module, _names in _COMMAND_MODULES)


class _VersionAction(argparse.Action):
    """``--version``, reading the version only when asked (it reads package metadata)."""

    def __init__(self, option_strings: Sequence[str], dest: str = argparse.SUPPRESS) -> None:
        super().__init__(
            option_strings,
            dest=dest,
            default=argparse.SUPPRESS,
            nargs=0,
            help="show program's version number and exit",
        )

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: object,
        option_string: str | None = None,
    ) -> None:
        from coperceive._version import version

        # stdout, like argparse's own "version" action (parser.exit(message=...) writes
        # to stderr, and the desktop app reads `--version` from stdout).
        print(f"coperceive {version()}", flush=True)
        parser.exit()


def build_parser(command: str | None = None) -> argparse.ArgumentParser:
    """The CLI parser. With ``command``, only that command's module is imported; without
    it (help, docs), every command is there."""
    return _build_parser(_modules_for(command))


def _modules_for(command: str | None) -> tuple[str, ...]:
    for module, names in _COMMAND_MODULES:
        if command in names:
            return (module,)
    if command is not None and command in _top_level_commands(_build_parser(())):
        return ()
    return _ALL_MODULES  # no command, or an unknown one: argparse lists every choice


def _top_level_commands(parser: argparse.ArgumentParser) -> set[str]:
    for action in parser._actions:  # pyright: ignore[reportPrivateUsage]
        if isinstance(action, argparse._SubParsersAction):  # pyright: ignore[reportPrivateUsage]
            choices = cast(dict[str, Any], action.choices)  # pyright: ignore[reportUnknownMemberType]
            return set(choices)
    return set()


def _command_of(argv: Sequence[str]) -> str | None:
    """The top-level command in ``argv``: its first argument that is not an option."""
    return next((arg for arg in argv if not arg.startswith("-")), None)


_BOX_COLOR_HELP = (
    "What a box takes its colour from: the agent it belongs to (agent, the default) or its "
    "class (class). How the agents themselves are coloured is --colour-by."
)
_NOT_COLOR = (
    "It is not --color, which only chooses whether boxes take their agent's colour or a "
    "class colour."
)


def _add_colour_by(parser: argparse.ArgumentParser, note: str) -> None:
    """``--colour-by type|agent`` on one export command; ``--color-by`` is the same flag.

    The choices are ``coperceive.agent_palette.AGENT_COLOR_MODES``, written out here so
    that building the parser stays free of that import. The second spelling is its own
    hidden argument: one argument with two option strings and a value is printed
    differently by the argparse of Python 3.13 and of earlier versions, and the CLI
    reference is compared with the help text on every supported version.
    """
    text = (
        "How each agent is coloured: type (the default) gives every agent the colour of "
        "its type; agent gives each agent its own colour, the same as in the viewer. "
    )
    choices = ("type", "agent")
    parser.add_argument(
        "--colour-by",
        dest="agent_colors",
        choices=choices,
        default="type",
        help=text + note + " Also accepted as --color-by.",
    )
    parser.add_argument(
        "--color-by",
        dest="agent_colors",
        choices=choices,
        default=argparse.SUPPRESS,
        help=argparse.SUPPRESS,
    )


def _add_against(parser: argparse.ArgumentParser, what: str) -> None:
    """``--against RUN`` with ``--agent``, ``--source`` and ``--radius-m`` on one export command."""
    parser.add_argument("--against", default=None, metavar="RUN", help=what)
    choice = (
        "of the output a two-run figure shows. Default: the output the viewer opens on (a "
        "vehicle's single output, else the first single one, else the first)."
    )
    parser.add_argument("--agent", default=None, help=f"With --against: the agent {choice}")
    parser.add_argument(
        "--source",
        default=None,
        help="With --against: the source (single or fused) of the output a two-run figure shows.",
    )
    parser.add_argument(
        "--radius-m",
        type=float,
        default=None,
        metavar="M",
        help="With --against: draw only what lies within M metres of the output's agent, a box "
        "by its centre, and count the boxes farther away. Default: every box the evaluations "
        "judged; ignored boxes outside that view are counted.",
    )


def _build_parser(modules: tuple[str, ...]) -> argparse.ArgumentParser:
    import importlib

    parser = argparse.ArgumentParser(
        prog="coperceive",
        description=("Cooperative multi-agent perception data tools."),
    )
    parser.add_argument("--version", action=_VersionAction)
    sub = parser.add_subparsers(dest="command")

    schema = sub.add_parser("schema", help="Print the on-disk schema version.")
    schema.set_defaults(func=_schema)

    capabilities = sub.add_parser(
        "capabilities", help="Print what this build supports, as JSON (for the desktop app)."
    )
    capabilities.set_defaults(func=_capabilities)

    bundle = sub.add_parser("bundle", help="Export or open a shareable result bundle.")
    bundle_commands = bundle.add_subparsers(dest="bundle_command", required=True)
    bundle_export = bundle_commands.add_parser("export", help="Write a .cpbundle from a run.")
    bundle_export.add_argument("run_id")
    bundle_export.add_argument(
        "--root", required=True, help="Scenes root the run was evaluated on."
    )
    bundle_export.add_argument("--predictions", required=True, help="Predictions root.")
    bundle_export.add_argument("-o", "--out", required=True, help="Output .cpbundle path.")
    bundle_export.add_argument("--title", default="")
    bundle_export.add_argument("--frames", default="worst:6")
    bundle_export.add_argument(
        "--dataset-id",
        default=None,
        help="The dataset the run was evaluated on, recorded in the bundle. A name never "
        "allows sensor data: only a demo scene's COMPLETE.json generator marker does.",
    )
    bundle_export.add_argument(
        "--include-sensor-data",
        action="store_true",
        help="Include LiDAR points and camera images for the included frames. Only "
        "Coperceive demo scenes qualify, and the frames must fit the cap.",
    )
    bundle_export.add_argument(
        "--sensor-max-bytes",
        type=int,
        default=None,
        help="Uncompressed sensor-data cap in bytes (default 50 MiB).",
    )
    bundle_export.add_argument("--include-full-predictions", action="store_true")
    bundle_export.add_argument(
        "--marker", action="append", default=[], help="Extra identifier to scrub."
    )
    _add_capsule_arguments(bundle_export)
    bundle_export.set_defaults(func=_bundle_export)
    bundle_preview = bundle_commands.add_parser("preview", help="Print the export review as JSON.")
    bundle_preview.add_argument("run_id")
    bundle_preview.add_argument("--root", required=True)
    bundle_preview.add_argument("--predictions", required=True)
    bundle_preview.add_argument("--title", default="")
    bundle_preview.add_argument("--frames", default="worst:6")
    bundle_preview.add_argument("--dataset-id", default=None)
    bundle_preview.add_argument("--include-sensor-data", action="store_true")
    bundle_preview.add_argument("--sensor-max-bytes", type=int, default=None)
    bundle_preview.add_argument("--include-full-predictions", action="store_true")
    bundle_preview.add_argument("--marker", action="append", default=[])
    _add_capsule_arguments(bundle_preview)
    bundle_preview.set_defaults(func=_bundle_preview)
    bundle_open = bundle_commands.add_parser("open", help="Verify and open a .cpbundle read-only.")
    bundle_open.add_argument("file")
    bundle_open.add_argument(
        "--data-root", default=None, help="App data folder for bundles/<sha>/."
    )
    bundle_open.add_argument(
        "--library-root",
        action="append",
        default=[],
        metavar="DIR",
        help="The recipient's library root. A bundle without sensor data uses a matching "
        "scene from here (same scene id, adapter and frame count). Repeatable.",
    )
    bundle_open.set_defaults(func=_bundle_open)

    demo = sub.add_parser("demo", help="Create the synthetic demo scene.")
    demo_sub = demo.add_subparsers(dest="demo_command")
    demo_create = demo_sub.add_parser("create", help="Write the demo scene into a new directory.")
    demo_create.add_argument("directory", help="New directory for the demo.")
    demo_create.add_argument("--seed", type=int, default=0)
    demo_create.set_defaults(func=_demo_create)

    serve = sub.add_parser("serve", help="Serve the local web app.")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8731)
    serve.add_argument(
        "--port-file",
        default=None,
        metavar="PATH",
        help="Write the port the server listens on to this file, as the one line "
        "port=<n>, before the first request is answered. With --port 0 the system picks "
        "a free port and this file is how the caller learns it. The directory must exist.",
    )
    serve.add_argument(
        "--exit-on-stdin-eof",
        action="store_true",
        default=False,
        help=argparse.SUPPRESS,
    )
    serve.add_argument("--root", required=True, help="Directory the server is allowed to touch.")
    serve.add_argument(
        "--token",
        default=None,
        help="Bearer token (deprecated for security; use COPERCEIVE_TOKEN or --token-file).",
    )
    serve.add_argument(
        "--token-file",
        default=None,
        metavar="PATH",
        help="Path to a file containing the bearer token: a regular file you own (not a "
        "symbolic link), mode 0600 or 0400.",
    )
    serve.add_argument(
        "--root-path",
        default="",
        help="URL prefix when the app sits behind a JupyterHub or similar proxy.",
    )
    serve.add_argument(
        "--maps",
        default=None,
        help="Shared HD-map root. Defaults to ROOT/maps when that directory exists.",
    )
    serve.add_argument(
        "--predictions",
        default=None,
        help="Predictions root. Defaults to ROOT/predictions when it holds a run.",
    )
    serve.add_argument(
        "--static",
        default=None,
        help="Serve this web build (a vite build directory with index.html) instead of "
        "the packaged one.",
    )
    serve.add_argument(
        "--media-root",
        action="append",
        default=[],
        metavar="DIR",
        help="Directory a scene's image links may resolve into, e.g. the dataset copy a "
        "staged scene links its camera directories to. Repeatable.",
    )
    serve.add_argument(
        "--allow-origin",
        default=None,
        help="Exact origin allowed for cross-origin requests.",
    )
    serve.add_argument(
        "--bundle-info",
        default=None,
        metavar="PATH",
        help="An opened result bundle's open.json. The scene summary then says whether "
        "sensor frames are included, from the recipient's local copy, or omitted.",
    )
    serve.add_argument(
        "--remote-stream-argv",
        default=None,
        help=(
            "JSON argv of a `coperceive dataset stream` reached over SSH: --root is then "
            "the local mirror of that cluster dataset (no Slurm job)."
        ),
    )
    serve.add_argument(
        "--remote-cache-dir", default=None, help="Local disk cache for --remote-stream-argv."
    )
    serve.add_argument(
        "--remote-cache-bytes", type=int, default=None, help="Cap of the local disk cache (bytes)."
    )
    serve.add_argument(
        "--heartbeat-file",
        default=None,
        metavar="PATH",
        help=(
            "The viewer job's lease file (coperceive remote start passes it). The server "
            "touches it at most every 10 s while it answers authenticated /api requests "
            "(/api/health does not count) and never recreates it, so an idle job still "
            "ends when its lease expires."
        ),
    )
    serve.set_defaults(func=_serve)

    scene = sub.add_parser("scene", help="Copy a scene into a self-contained library folder.")
    scene_sub = scene.add_subparsers(dest="scene_command", required=True)
    pack = scene_sub.add_parser(
        "pack",
        help="Pack one scene. Image paths are materialised as real files.",
    )
    pack.add_argument("source", help="Scene directory (manifest.json plus tables).")
    pack.add_argument("dest", help="Library directory. The scene is written as a child of this.")
    pack.add_argument(
        "--images",
        default="full",
        choices=("full", "preview", "none"),
        help="full copies image bytes, preview writes 640 px JPEG quality 85, none skips images.",
    )
    pack.add_argument(
        "--media-root",
        action="append",
        default=[],
        metavar="DIR",
        help="A symlink target may resolve here. Repeatable.",
    )
    pack.add_argument(
        "--griffin-root",
        default=None,
        metavar="DIR",
        help="Raw Griffin release root. Image paths may resolve here.",
    )
    pack.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the byte count for the chosen image option and do not write.",
    )
    pack.add_argument(
        "--force",
        action="store_true",
        help="Pack even if the plan is more than 3× the listed images plus scene files.",
    )
    pack.set_defaults(func=_scene_pack)

    for module in _ALL_MODULES:
        if module in modules:
            add_parser = cast(Callable[[Any], None], importlib.import_module(module).add_parser)
            add_parser(sub)

    download = sub.add_parser("download", help="Download a dataset.")
    download_sub = download.add_subparsers(dest="dataset", required=True)
    griffin_download = download_sub.add_parser(
        "griffin",
        help="Download Griffin archives from the Hugging Face dataset.",
    )
    griffin_download.add_argument(
        "--subset",
        required=True,
        choices=("25m", "40m", "55m", "random"),
    )
    griffin_download.add_argument(
        "--components",
        default=None,
        help="Comma-separated list: metadata, lidar, or an archive basename.",
    )
    griffin_download.add_argument("--preset", default=None, choices=("dev",))
    griffin_download.add_argument(
        "--dest",
        required=True,
        help="Directory outside this repository.",
    )
    griffin_download.add_argument(
        "--dry-run",
        action="store_true",
        help="Print exact Hub sizes and the licence status. Write nothing.",
    )
    griffin_download.add_argument(
        "--accept-griffin-terms",
        action="store_true",
        help="Record the MIT acknowledgement once for this machine, outside the repository.",
    )
    griffin_download.set_defaults(func=_download_griffin)

    convert = sub.add_parser("convert", help="Convert a raw dataset.")
    convert_sub = convert.add_subparsers(dest="dataset", required=True)
    griffin_convert = convert_sub.add_parser(
        "griffin",
        help="Convert an extracted Griffin release to schema 1 scenes.",
    )
    griffin_convert.add_argument(
        "--subset",
        required=True,
        choices=("25m", "40m", "55m", "random"),
    )
    griffin_convert.add_argument(
        "--raw-root",
        required=True,
        help="Extracted griffin-release directory.",
    )
    griffin_convert.add_argument(
        "--out",
        required=True,
        help="One hybrid directory per scene is written here.",
    )
    griffin_convert.add_argument(
        "--workers",
        type=int,
        default=0,
        help="Parallel scenes. 0 uses up to 8 processes.",
    )
    griffin_convert.set_defaults(func=_convert_griffin)

    validate = sub.add_parser(
        "validate",
        help="Write a JSON report and a Markdown report for schema 1 scenes.",
    )
    validate.add_argument("root", help="A scene directory, or a directory of scene directories.")
    validate.add_argument(
        "--json",
        default="coperceive-validate.json",
        help="JSON report path. Relative paths are written from the current directory.",
    )
    validate.add_argument(
        "--markdown",
        default="coperceive-validate.md",
        help="Markdown report path.",
    )
    validate.add_argument(
        "--strict",
        action="store_true",
        help="Exit 1 when the report contains a hard failure. The default exit is 0.",
    )
    validate.add_argument(
        "--maps",
        default=None,
        help="Shared HD-map root. Defaults to ROOT/maps when that directory holds a map.",
    )
    validate.add_argument(
        "--progress-json",
        action="store_true",
        help="Print NDJSON progress lines (coperceive-progress-1) on stdout, one JSON object "
        "per line, in place of the plain lines: each scene as it is read, each of its six "
        "checks as it starts, the two report paths, and last a 'result' line with the "
        "findings. The report files are the same with or without it (for the desktop app).",
    )
    validate.set_defaults(func=_validate)

    export = sub.add_parser("export", help="Export a scene to another format.")
    export_sub = export.add_subparsers(dest="export_format", required=True)
    rerun_export = export_sub.add_parser(
        "rerun",
        help="Write a Rerun .rrd. Requires the viewer extra.",
    )
    rerun_export.add_argument("scene", help="One schema 1 scene directory.")
    rerun_export.add_argument("--out", required=True, help="Path of the .rrd file.")
    rerun_export.set_defaults(func=_export_rerun)
    sequence_export = export_sub.add_parser(
        "sequence",
        help="Write one camera's images to MP4, GIF, or PNG. MP4 needs ffmpeg.",
    )
    sequence_export.add_argument("scene", help="One schema 1 scene directory.")
    sequence_export.add_argument("--out", required=True, help="File, or a directory of PNG frames.")
    sequence_export.add_argument("--agent", required=True, help="Agent that owns the camera.")
    sequence_export.add_argument("--sensor", required=True, help="Camera sensor id.")
    sequence_export.add_argument("--start-us", type=int, default=None, help="Inclusive start, µs.")
    sequence_export.add_argument("--end-us", type=int, default=None, help="Inclusive end, µs.")
    sequence_export.add_argument("--fps", type=int, default=10, help="File rate. Default 10.")
    sequence_export.add_argument("--width", type=int, default=0, help="0 keeps the image width.")
    sequence_export.add_argument("--height", type=int, default=0, help="0 keeps the image height.")
    sequence_export.add_argument(
        "--format",
        choices=("mp4", "gif", "png"),
        default=None,
        help="mp4, gif, or png. Default follows the --out suffix, or png for a directory.",
    )
    sequence_export.set_defaults(func=_export_sequence)
    bev_export = export_sub.add_parser(
        "bev",
        help="Write a bird's-eye PNG or SVG of one sample.",
    )
    bev_export.add_argument("scene", help="One schema 1 scene directory.")
    bev_export.add_argument("--out", required=True, help="Path ending in .png or .svg.")
    bev_export.add_argument("--time-us", type=int, default=None, help="Recorded sample, µs.")
    bev_export.add_argument("--maps", default=None, help="Directory of sidecar maps.")
    bev_export.add_argument(
        "--format",
        choices=("png", "svg"),
        default=None,
        help="png or svg. Default follows the --out suffix.",
    )
    bev_export.add_argument("--theme", choices=("dark", "light"), default="dark")
    bev_export.add_argument(
        "--color", choices=("agent", "class"), default="agent", help=_BOX_COLOR_HELP
    )
    _add_colour_by(
        bev_export, f"Points, trails, markers and agent-coloured boxes follow it. {_NOT_COLOR}"
    )
    bev_export.add_argument(
        "--run", default=None, help="Draw the match rows of this evaluated run at the sample."
    )
    bev_export.add_argument(
        "--predictions",
        default=None,
        help="Predictions root. Defaults to <scene>/../predictions when it holds a run.",
    )
    _add_against(
        bev_export,
        "Draw --run (A) and this run (B) in two panels on one extent, with the AP of both per "
        "distance and occlusion bin below, from their box comparison. Both runs must have "
        "evaluated the scene under one protocol and threshold list, as for eval compare.",
    )
    bev_export.set_defaults(func=_export_bev)
    overlay_export = export_sub.add_parser(
        "overlay",
        help="Write a camera image with boxes and lidar projected on it.",
    )
    overlay_export.add_argument("scene", help="One schema 1 scene directory.")
    overlay_export.add_argument("--out", required=True, help="Path ending in .png or .svg.")
    overlay_export.add_argument("--agent", required=True, help="Agent that owns the camera.")
    overlay_export.add_argument("--sensor", required=True, help="Camera sensor id.")
    overlay_export.add_argument("--time-us", type=int, default=None, help="Recorded sample, µs.")
    overlay_export.add_argument(
        "--format",
        choices=("png", "svg"),
        default=None,
        help="png or svg. Default follows the --out suffix.",
    )
    overlay_export.add_argument("--theme", choices=("dark", "light"), default="dark")
    overlay_export.add_argument(
        "--color", choices=("agent", "class"), default="agent", help=_BOX_COLOR_HELP
    )
    _add_colour_by(
        overlay_export, f"Projected lidar and agent-coloured boxes follow it. {_NOT_COLOR}"
    )
    overlay_export.set_defaults(func=_export_overlay)
    paper_export = export_sub.add_parser(
        "paper",
        help="Write a zip of LaTeX tables and figures for a paper.",
    )
    paper_export.add_argument("--out", required=True, help="Zip path. The name must end in .zip.")
    paper_export.add_argument(
        "--run", default=None, help="Scored run id under the predictions root."
    )
    paper_export.add_argument("--predictions", default=None, help="Predictions root.")
    paper_export.add_argument(
        "--scenes", default=None, help="Scene library, for qualitative frames."
    )
    paper_export.add_argument("--compare", default=None, help="coperceive-compare JSON. Optional.")
    paper_export.add_argument(
        "--degradation", default=None, help="coperceive-degradation JSON. Optional."
    )
    paper_export.add_argument(
        "--failures", default=None, help="coperceive-failures JSON. Optional."
    )
    paper_export.add_argument(
        "--repro-card",
        action="append",
        default=[],
        help="A repro card JSON file or a directory of them. Repeatable.",
    )
    paper_export.add_argument(
        "--capsules",
        action="store_true",
        help="Put the capsule of each run in the tables (capsule.json in the run folder, or an "
        "opened bundle's card) into the zip, and its id beside the results. A capsule names "
        "the job's settings, such as the partition: read it before you publish it.",
    )
    paper_export.add_argument(
        "--capsule-base-url",
        default=None,
        metavar="URL",
        help="With --capsules: the http or https address where you will publish the zip's "
        "contents. Each id then links to URL/capsules/<file>. Nothing is contacted.",
    )
    paper_export.add_argument("--bookmarks", default=None, help="Bookmark list JSON. Optional.")
    paper_export.add_argument(
        "--frames",
        default=None,
        help="JSON list of frames: scene_id, time_us, and optional agent_id and sensor_id.",
    )
    paper_export.add_argument("--decimals", type=int, default=3, help="Decimal places. 0 to 6.")
    paper_export.add_argument("--bold-best", action=argparse.BooleanOptionalAction, default=True)
    paper_export.add_argument(
        "--include-counts", action=argparse.BooleanOptionalAction, default=True
    )
    paper_export.add_argument(
        "--metric",
        action="append",
        default=None,
        choices=("precision", "recall", "ap", "recovered", "lost_by_fusion"),
        help="Metric column. Repeatable. Default: precision, recall, ap.",
    )
    paper_export.add_argument(
        "--qualitative",
        action="store_true",
        help="Draw bookmarked frames whose dataset is on the allow list.",
    )
    paper_export.add_argument(
        "--allow-dataset",
        action="append",
        default=[],
        help="Opt in a dataset for qualitative frames. Fixtures are already allowed. "
        "Griffin and CARLA can be named. OPV2V, V2XSet and V2V4Real are never drawn.",
    )
    _add_against(
        paper_export,
        "Also draw --run (A) and this run (B) in two panels for each qualitative frame, and "
        "the AP of both per distance and occlusion bin for its scene. Needs --qualitative and "
        "frames. Both runs must have evaluated the scene under one protocol and threshold list, "
        "as for eval compare.",
    )
    _add_colour_by(paper_export, "Only the qualitative frames follow it.")
    paper_export.set_defaults(func=_export_paper)

    dataset = sub.add_parser("dataset", help="Dataset catalog and operations.")
    dataset_sub = dataset.add_subparsers(dest="dataset_command", required=True)

    catalog_parser = dataset_sub.add_parser("catalog", help="Print dataset catalog as JSON.")
    catalog_parser.set_defaults(func=_dataset_catalog)

    dry_run_parser = dataset_sub.add_parser("dry-run", help="Dry run dataset preset download.")
    dry_run_parser.add_argument("dataset", help="Dataset ID (e.g. griffin).")
    dry_run_parser.add_argument("preset", help="Preset ID (e.g. dev, one-scene, full).")
    dry_run_parser.add_argument("--dest", required=True, help="Destination directory.")
    dry_run_parser.set_defaults(func=_dataset_dry_run)

    prepare_parser = dataset_sub.add_parser(
        "prepare", help="Prepare selected scenes into the cluster cache (CPU-only)."
    )
    prepare_parser.add_argument(
        "--adapter", required=True, choices=("griffin", "opv2v", "v2xset", "v2v4real", "dair-v2x-c")
    )
    prepare_parser.add_argument("--raw-root", required=True)
    prepare_parser.add_argument(
        "--split", default=None, help="The split to prepare (OPV2V/V2XSet)."
    )
    prepare_parser.add_argument("--cache", required=True, help="The split cache directory.")
    prepare_parser.add_argument("--scenes", default=None, help="Comma-separated scene ids.")
    prepare_parser.add_argument("--all", action="store_true", help="Prepare every scene.")
    prepare_parser.add_argument("--workers", type=int, default=1)
    prepare_parser.add_argument(
        "--images",
        choices=("originals", "previews"),
        default="originals",
        help="Camera images: read the dataset's originals, or also save 640 px previews.",
    )
    prepare_parser.add_argument(
        "--verbose", action="store_true", help="Print the full traceback on failure."
    )
    prepare_parser.set_defaults(func=_dataset_prepare)

    status_parser = dataset_sub.add_parser(
        "status", help="Per-scene states from a cache directory."
    )
    status_parser.add_argument("--cache", required=True)
    status_parser.add_argument(
        "--live-claims",
        action="store_true",
        help="Also list the preparing scenes a queued or running job still holds (one squeue).",
    )
    status_parser.add_argument(
        "--verbose", action="store_true", help="Print the full traceback on failure."
    )
    status_parser.set_defaults(func=_dataset_status)

    previews_parser = dataset_sub.add_parser(
        "previews", help="Disk used by camera previews in a cache; --remove deletes them."
    )
    previews_parser.add_argument(
        "--cache-root", required=True, help="<results_root>/coperceive-cache"
    )
    previews_parser.add_argument(
        "--remove", action="store_true", help="Delete the previews (only), keeping the scenes."
    )
    previews_parser.add_argument(
        "--verbose", action="store_true", help="Print the full traceback on failure."
    )
    previews_parser.set_defaults(func=_dataset_previews)

    stream_parser = dataset_sub.add_parser(
        "stream",
        help="Read-only file streamer for viewing a prepared dataset over SSH (stdin/stdout).",
    )
    stream_parser.add_argument(
        "--root",
        action="append",
        required=True,
        help="Allowed root; the first is the cache split directory paths start from.",
    )
    stream_parser.set_defaults(func=_dataset_stream)

    detect_parser = dataset_sub.add_parser(
        "detect", help="Identify a raw cluster dataset's built-in adapter and split."
    )
    detect_parser.add_argument("--path", required=True, help="A raw dataset or split directory.")
    detect_parser.add_argument("--max-scenes", type=int, default=5000)
    detect_parser.add_argument(
        "--verbose", action="store_true", help="Print the full traceback on failure."
    )
    detect_parser.set_defaults(func=_dataset_detect)

    index_parser = dataset_sub.add_parser(
        "index", help="List every scene of a raw cluster dataset (metadata only)."
    )
    index_parser.add_argument(
        "--adapter", required=True, choices=("griffin", "opv2v", "v2xset", "v2v4real", "dair-v2x-c")
    )
    index_parser.add_argument("--raw-root", required=True)
    index_parser.add_argument(
        "--split",
        default=None,
        help="The split to index (OPV2V/V2XSet). Required when the root holds several.",
    )
    index_parser.add_argument("--max-scenes", type=int, default=5000)
    index_parser.add_argument("--max-entries", type=int, default=200000)
    index_parser.add_argument("--timeout", type=float, default=30.0)
    index_parser.add_argument(
        "--verbose", action="store_true", help="Print the full traceback on failure."
    )
    index_parser.add_argument(
        "--progress-json",
        action="store_true",
        help="Print NDJSON progress lines (coperceive-progress-1) on stdout, the index "
        "document last in a 'result' line (for the desktop app).",
    )
    index_parser.set_defaults(func=_dataset_index)

    stats_parser = dataset_sub.add_parser(
        "stats",
        help="Write the statistics of a folder of prepared scenes as JSON.",
        description="Counts and distributions of the prepared scenes under ROOT: scenes, "
        "samples, agents, classes, box sizes, object range, timing, pose steps and how well "
        "agents agree on shared tracks. Reads the scene tables only, never point data. Time "
        "grows with the number of boxes and, in each scene, with the square of the poses per "
        "agent times the square of the number of agents; memory grows with the number of "
        "boxes and poses. The document describes the scenes it read, which may be a small "
        "sample of a dataset, and holds no path, user or host name.",
    )
    stats_parser.add_argument(
        "root", metavar="ROOT", help="A folder of scene folders, or one scene folder."
    )
    stats_parser.add_argument(
        "--out",
        default=None,
        help="Where to write the document. Default: ROOT/.coperceive-index/dataset-stats.json. "
        "Needed when ROOT is one scene folder or cannot be written to.",
    )
    stats_parser.add_argument(
        "--label",
        default=None,
        help="The name of these scenes in the document and in reports. Default: the adapter "
        "name the scenes record.",
    )
    stats_parser.set_defaults(func=_dataset_stats)

    diff_parser = dataset_sub.add_parser(
        "diff",
        help="Compare statistics documents: tables and bin-by-bin differences.",
        description="Compare two or more documents written by `dataset stats`: side-by-side "
        "tables and bin-by-bin differences as JSON, and one self-contained HTML report (no "
        "script, nothing loaded from elsewhere). Pass --html, --json or both. It compares "
        "the scenes the documents were computed from, which may be a small sample of each "
        "dataset. Every document is checked first; one of another format version, or "
        "computed with other timing limits than the first, is refused. Reads only the "
        "documents, never a scene.",
    )
    diff_parser.add_argument(
        "stats",
        nargs="+",
        metavar="STATS",
        help="A statistics file, or a folder of scenes `dataset stats` was run on without "
        "--out. Give two or more; the first is the reference.",
    )
    diff_parser.add_argument(
        "--html", default=None, metavar="FILE", help="Write the HTML report to FILE."
    )
    diff_parser.add_argument(
        "--json", default=None, metavar="FILE", help="Write the comparison as JSON to FILE."
    )
    diff_parser.set_defaults(func=_dataset_diff)

    report_parser = dataset_sub.add_parser(
        "app",
        help="Print one answer for the dataset report of the app's Library as JSON (for the "
        "desktop app). To compare yourself, use `dataset diff`.",
        description="list: the statistics documents of ROOT and of each folder directly in "
        "it, with their labels and totals, or what is wrong with them. report: the HTML "
        "report of the documents of the --folder names given, in that order (the first is "
        "the reference): the page `dataset diff --html` writes for them, or the reason "
        "there is none. Reads only the documents; writes nothing.",
    )
    report_parser.add_argument("root", metavar="ROOT", help="The library folder.")
    report_parser.add_argument(
        "request", choices=("list", "report"), metavar="REQUEST", help="list or report."
    )
    report_parser.add_argument(
        "--folder",
        action="append",
        default=[],
        metavar="FOLDER",
        help="A folder directly in ROOT that holds a statistics document, or . for ROOT "
        "itself, as `list` names it. Give it once per document of a report.",
    )
    report_parser.set_defaults(func=_dataset_app)

    job_parser = dataset_sub.add_parser("download", help="Download and convert dataset preset.")
    job_parser.add_argument("dataset", help="Dataset ID (e.g. griffin).")
    job_parser.add_argument("preset", help="Preset ID (e.g. dev, one-scene, full).")
    job_parser.add_argument("--dest", required=True, help="Destination library root.")
    job_parser.add_argument(
        "--accept-terms", action="store_true", help="Accept dataset licence terms."
    )
    job_parser.set_defaults(func=_dataset_download)

    return parser


def main(argv: list[str] | None = None) -> None:
    arguments = sys.argv[1:] if argv is None else argv
    if arguments[:1] == ["--version"]:
        parser = _build_parser(())
    else:
        parser = build_parser(_command_of(arguments))
    args = parser.parse_args(arguments)
    func = getattr(args, "func", None)
    if func is None:
        parser.print_help()
        return
    func(args)


def _add_capsule_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--capsule",
        action="store_true",
        help="Embed the run's capsule (repro card version 2) as repro/card.json, with the "
        "bytes coperceive repro export --capsule writes. Needs the job spec beside the run's "
        "job script under PREDICTIONS/.slurm.",
    )
    parser.add_argument(
        "--checkpoint",
        default=None,
        help="With --capsule: a copy of the checkpoint the run loaded, when it is not at the "
        "path the run recorded. Its md5 must equal the one the run recorded.",
    )


def _bundle_request(args: argparse.Namespace, out: Path) -> BundleExportRequest:
    from coperceive.bundle import BundleExportRequest
    from coperceive.bundle.sensor import SENSOR_MAX_BYTES

    if args.checkpoint and not args.capsule:
        raise ValueError("--checkpoint is used with --capsule.")
    return BundleExportRequest(
        run_id=args.run_id,
        scenes_root=Path(args.root),
        predictions_root=Path(args.predictions),
        out=out,
        title=args.title,
        frames=args.frames,
        dataset_id=args.dataset_id,
        include_sensor_data=args.include_sensor_data,
        sensor_max_bytes=(
            SENSOR_MAX_BYTES if args.sensor_max_bytes is None else args.sensor_max_bytes
        ),
        include_full_predictions=args.include_full_predictions,
        extra_markers=tuple(args.marker),
        capsule=args.capsule,
        checkpoint=None if args.checkpoint is None else Path(args.checkpoint),
    )


def _bundle_export(args: argparse.Namespace) -> None:
    from coperceive.bundle import export_bundle

    try:
        path = export_bundle(_bundle_request(args, Path(args.out)))
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(2) from exc
    print(f"wrote {path}")
    import zipfile

    with zipfile.ZipFile(path) as archive:
        _print_omitted_links(json.loads(archive.read("bundle.json")))


def _print_omitted_links(manifest: dict[str, object]) -> None:
    """Say so when a prepared scene's raw camera link was left out (stderr: stdout is data)."""
    if manifest.get("omitted_links"):
        print("The link to the raw camera folder is not included.", file=sys.stderr)


def _bundle_preview(args: argparse.Namespace) -> None:
    from coperceive.bundle import preview_bundle

    try:
        manifest = preview_bundle(_bundle_request(args, Path(".coperceive-preview.cpbundle")))
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(2) from exc
    _print_omitted_links(manifest)
    print(json.dumps(manifest, indent=2))


def _bundle_open(args: argparse.Namespace) -> None:
    from coperceive.bundle import open_bundle

    data_root = Path(args.data_root) if args.data_root else Path.home() / ".coperceive"
    library_roots = tuple(Path(item) for item in args.library_root)
    try:
        opened = open_bundle(Path(args.file), data_root=data_root, library_roots=library_roots)
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(2) from exc
    print(f"opened {opened.root}")
    print(f"run {opened.manifest.get('run_id')} schema {opened.manifest.get('schema_version')}")
    print(f"scenes {opened.scenes_root}")
    print(f"predictions {opened.predictions_root}")
    print(f"report {opened.report_path}")


def _demo_create(args: argparse.Namespace) -> None:
    from coperceive.demo import create

    try:
        result = create(args.directory, seed=args.seed)
    except (OSError, RuntimeError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(2) from exc
    print(f"wrote {result.root}")
    print(f"scenes {result.scenes / 'demo-junction'}")
    print(f"predictions {result.predictions}")
    print(f"mAP@0.5 {result.map_50:.3f} (simulated, not a model result)")
    print(f"bytes {result.bytes} seconds {result.seconds:.2f}")


def _scene_pack(args: argparse.Namespace) -> None:
    from coperceive.scene.pack import PackError, pack_scene

    try:
        pack_scene(
            Path(args.source),
            Path(args.dest),
            images=args.images,
            media_roots=[Path(item) for item in args.media_root],
            griffin_root=None if args.griffin_root is None else Path(args.griffin_root),
            dry_run=args.dry_run,
            force=args.force,
        )
    except PackError as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(3) from exc


def _validate(args: argparse.Namespace) -> None:
    from contextlib import nullcontext
    from pathlib import Path

    from coperceive.progress_json import ProgressStream

    # With --progress-json stdout carries progress lines only: "started" before the heavy
    # imports, "loading" while they run, "working" while the scenes are read and checked,
    # the two paths in a "written" event, and the counts and findings in the "result" line.
    stream = ProgressStream() if args.progress_json else None
    if stream is not None:
        stream.started()
    with stream.loading() if stream is not None else nullcontext():
        from coperceive.validate import (
            findings_document,
            validate_root,
            warning_count,
            write_report,
        )

    root = Path(args.root)
    if not root.is_dir():
        print(f"not a directory: {root}", file=sys.stderr)
        raise SystemExit(2)
    json_path = Path(args.json)
    markdown_path = Path(args.markdown)
    with stream.loading("working") if stream is not None else nullcontext():
        report = validate_root(
            root,
            maps=None if args.maps is None else Path(args.maps),
            progress=None if stream is None else stream.emit,
        )
        write_report(report, json_path, markdown_path)
    aggregate = report["aggregate"]
    if stream is not None:
        stream.emit({"event": "written", "json": str(json_path), "markdown": str(markdown_path)})
        stream.result(findings_document(report))
    else:
        print(f"wrote {json_path}")
        print(f"wrote {markdown_path}")
    if isinstance(aggregate, dict):
        values = cast(dict[object, object], aggregate)
        hard = values.get("hard_failure_count")
        if stream is None:
            print(
                "scenes {scenes_read} failed {scenes_failed} missing_frames {missing_frames} "
                "warnings {warnings} hard {hard}".format(
                    scenes_read=values.get("scenes_read"),
                    scenes_failed=values.get("scenes_failed"),
                    missing_frames=values.get("missing_frames"),
                    warnings=warning_count(report),
                    hard=hard,
                )
            )
        if args.strict and type(hard) is int and hard > 0:
            raise SystemExit(1)


def _export_sequence(args: argparse.Namespace) -> None:
    from pathlib import Path

    from coperceive.sequence_export import SequenceExportError, export_camera_sequence
    from coperceive.store import read_scene

    scene_dir = Path(args.scene)
    if not (scene_dir / "manifest.json").is_file():
        print(f"not a scene directory: {scene_dir}", file=sys.stderr)
        raise SystemExit(2)
    dest = Path(args.out)
    fmt = args.format
    if not isinstance(fmt, str):
        suffix = dest.suffix.lower()
        if suffix == ".mp4":
            fmt = "mp4"
        elif suffix == ".gif":
            fmt = "gif"
        elif suffix == ".png":
            fmt = "png"
        else:
            fmt = "png"
    try:
        result = export_camera_sequence(
            read_scene(scene_dir),
            scene_dir,
            dest,
            agent_id=args.agent,
            sensor_id=args.sensor,
            start_us=args.start_us,
            end_us=args.end_us,
            fps=args.fps,
            width=args.width,
            height=args.height,
            format=fmt,
        )
    except SequenceExportError as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(2) from exc
    print(f"wrote {result.dest}")
    print(f"frames {result.frames} width {result.width} height {result.height} fps {result.fps}")


def _scene_dir(args: argparse.Namespace) -> Path:
    scene_dir = Path(args.scene)
    if not (scene_dir / "manifest.json").is_file():
        print(f"not a scene directory: {scene_dir}", file=sys.stderr)
        raise SystemExit(2)
    return scene_dir


def _export_bev(args: argparse.Namespace) -> None:
    from pathlib import Path

    from coperceive.errors import CoperceiveError
    from coperceive.evaluation.predictions import predictions_root
    from coperceive.evalview import EvalViewError, frame_rows
    from coperceive.hdmap.store import find_map, load_map, scene_map_name
    from coperceive.plot import PlotError, PredictionDraw, prediction_draws, render_bev
    from coperceive.store import read_scene
    from coperceive.viewdata import pose_times

    scene_dir = _scene_dir(args)
    scene = read_scene(scene_dir)
    hdmap = None
    maps = args.maps
    root = Path(maps) if isinstance(maps, str) else scene_dir.parent / "maps"
    name = scene_map_name(scene)
    if name is not None and root.is_dir():
        directory = find_map(root, name)
        if directory is not None:
            hdmap = load_map(directory)
    time_us = args.time_us if isinstance(args.time_us, int) else None
    predictions: tuple[PredictionDraw, ...] = ()
    run_id = args.run
    against = args.against
    if against is None and (args.agent, args.source, args.radius_m) != (None, None, None):
        print(
            "--agent, --source and --radius-m belong to a two-run figure; add --against RUN "
            "or leave them out",
            file=sys.stderr,
        )
        raise SystemExit(2)
    if against is not None and run_id is None:
        print("--against needs the first run too: add --run RUN", file=sys.stderr)
        raise SystemExit(2)
    if against is not None and args.color == "class":
        print(
            "--color class has no effect with --against: the boxes of a two-run figure take "
            "the colour of their status; leave it out",
            file=sys.stderr,
        )
        raise SystemExit(2)
    if isinstance(run_id, str):
        override = Path(args.predictions) if isinstance(args.predictions, str) else None
        store = predictions_root(scene_dir.resolve().parent, override)
        if store is None:
            print("no predictions root", file=sys.stderr)
            raise SystemExit(2)
        times = pose_times(scene)
        when = time_us if time_us is not None else (times[0] if times else None)
        if when is None:
            print("scene has no pose times", file=sys.stderr)
            raise SystemExit(2)
        if isinstance(against, str):
            _export_bev_pair(args, scene, store, run_id, against, when, hdmap)
            return
        try:
            body = frame_rows(store, run_id, scene_dir.resolve().name, when, compare=None)
            predictions = prediction_draws(cast(list[dict[str, object]], body["rows"]))
        except (EvalViewError, PlotError, CoperceiveError, ValueError, OSError) as exc:
            print(f"predictions: {exc}", file=sys.stderr)
            raise SystemExit(2) from exc
    try:
        result = render_bev(
            scene,
            Path(args.out),
            time_us=time_us,
            hdmap=hdmap,
            format=args.format if isinstance(args.format, str) else None,
            theme=args.theme,
            color_by=args.color,
            predictions=predictions,
            agent_colors=args.agent_colors,
        )
    except PlotError as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(2) from exc
    print(f"wrote {result.dest}")
    print(
        f"time_us {result.time_us} width {result.width} height {result.height} "
        f"points {result.points} boxes {result.boxes} map {int(result.map_drawn)} "
        f"predictions {result.predictions}"
    )


def _export_bev_pair(
    args: argparse.Namespace,
    scene: Scene,
    store: Path,
    run_a: str,
    run_b: str,
    time_us: int,
    hdmap: HdMap | None,
) -> None:
    """``export bev --run A --against B``: both runs in two panels, with their bars."""
    from coperceive.comparison_figure import read_figure
    from coperceive.errors import CoperceiveError
    from coperceive.plot import PlotError, render_bev_pair

    try:
        figure = read_figure(
            store,
            scene,
            Path(args.scene).resolve().name,
            run_a,
            run_b,
            time_us=time_us,
            agent_id=args.agent,
            source=args.source,
        )
        pair = figure.pair
        if pair is None:
            raise PlotError("nothing to plot at this sample")
        result = render_bev_pair(
            scene,
            Path(args.out),
            pair,
            bars=figure.bars,
            hdmap=hdmap,
            format=args.format if isinstance(args.format, str) else None,
            theme=args.theme,
            agent_colors=args.agent_colors,
            radius_m=args.radius_m,
        )
    except (PlotError, CoperceiveError, ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(2) from exc
    for note in figure.notes:
        print(note)
    print(f"wrote {result.dest}")
    print(
        f"time_us {result.time_us} width {result.width} height {result.height} "
        f"points {result.points} map {int(result.map_drawn)} "
        f"output {pair.agent_id}/{pair.source} boxes_a {result.boxes[0]} "
        f"boxes_b {result.boxes[1]} outside_a {sum(result.outside[0].values())} "
        f"outside_b {sum(result.outside[1].values())}"
    )


def _export_overlay(args: argparse.Namespace) -> None:
    from pathlib import Path

    from coperceive.plot import PlotError, render_overlay
    from coperceive.store import read_scene

    scene_dir = _scene_dir(args)
    try:
        result = render_overlay(
            read_scene(scene_dir),
            scene_dir,
            Path(args.out),
            agent_id=args.agent,
            sensor_id=args.sensor,
            time_us=args.time_us,
            format=args.format if isinstance(args.format, str) else None,
            theme=args.theme,
            color_by=args.color,
            agent_colors=args.agent_colors,
        )
    except PlotError as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(2) from exc
    print(f"wrote {result.dest}")
    print(
        f"time_us {result.time_us} width {result.width} height {result.height} "
        f"points {result.points} boxes {result.boxes}"
    )


def _export_paper(args: argparse.Namespace) -> None:
    from coperceive.paper_export import PaperExportError, export_paper, paper_inputs_from_cli

    metrics = ("precision", "recall", "ap") if args.metric is None else tuple(args.metric)
    try:
        options, paper_inputs = paper_inputs_from_cli(
            run_id=args.run,
            predictions=None if args.predictions is None else Path(args.predictions),
            scenes=None if args.scenes is None else Path(args.scenes),
            compare=None if args.compare is None else Path(args.compare),
            degradation=None if args.degradation is None else Path(args.degradation),
            failures=None if args.failures is None else Path(args.failures),
            repro_cards=tuple(Path(item) for item in args.repro_card),
            capsules=bool(args.capsules),
            capsule_base_url=args.capsule_base_url,
            bookmarks=None if args.bookmarks is None else Path(args.bookmarks),
            frames_json=args.frames,
            decimals=args.decimals,
            bold_best=bool(args.bold_best),
            include_counts=bool(args.include_counts),
            metrics=metrics,
            qualitative=bool(args.qualitative),
            allow_datasets=tuple(args.allow_dataset),
            agent_colors=args.agent_colors,
            against=args.against,
            output_agent=args.agent,
            output_source=args.source,
            radius_m=args.radius_m,
        )
        manifest = export_paper(Path(args.out), options, paper_inputs)
    except PaperExportError as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(2) from exc
    print(f"wrote {args.out}")
    notes = manifest.get("notes")
    if isinstance(notes, list):
        for note in cast(list[object], notes):
            if isinstance(note, str):
                print(note)


def _export_rerun(args: argparse.Namespace) -> None:
    from pathlib import Path

    from coperceive.rerun_export import RerunUnavailable, export_rerun
    from coperceive.store import read_scene

    scene_dir = Path(args.scene)
    if not (scene_dir / "manifest.json").is_file():
        print(f"not a scene directory: {scene_dir}", file=sys.stderr)
        raise SystemExit(2)
    try:
        samples = export_rerun(read_scene(scene_dir), Path(args.out))
    except RerunUnavailable as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(2) from exc
    print(f"wrote {args.out}")
    print(f"samples {samples}")


def _failure_line(exc: BaseException) -> str:
    """One plain line for a failed dataset command: no traceback, no newlines."""
    import yaml

    from coperceive.adapters.readers.records import yaml_error_line

    if isinstance(exc, OSError) and exc.filename:
        reason = exc.strerror or type(exc).__name__
        return f"could not read {exc.filename}: {reason}"
    if isinstance(exc, yaml.YAMLError):
        return f"could not read a YAML file: {yaml_error_line(exc)}"
    text = " ".join(str(exc).split())
    return text or type(exc).__name__


def _dataset_failure(
    args: argparse.Namespace, exc: BaseException, *, known: type[BaseException]
) -> str:
    """Print the one-line error to stderr (the traceback with --verbose) and return it."""
    import traceback

    import yaml

    line = _failure_line(exc)
    if not isinstance(exc, (known, ValueError, OSError, yaml.YAMLError)):
        line = f"{type(exc).__name__}: {line}"
    print(f"coperceive dataset {args.dataset_command}: {line}", file=sys.stderr)
    if getattr(args, "verbose", False):
        traceback.print_exception(exc, file=sys.stderr)
    else:
        print("Run again with --verbose for the full traceback.", file=sys.stderr)
    return line


def _dataset_prepare(args: argparse.Namespace) -> None:
    import json

    from coperceive.cluster_datasets import DatasetError, prepare_cluster_dataset

    scenes = (
        None if args.all or not args.scenes else [part for part in args.scenes.split(",") if part]
    )

    def progress(event: dict[str, object]) -> None:
        print(json.dumps(event), flush=True)

    try:
        status = prepare_cluster_dataset(
            args.adapter,
            args.raw_root,
            args.cache,
            scenes=scenes,
            workers=max(1, args.workers),
            progress=progress,
            split=args.split,
            images=args.images,
        )
    except Exception as exc:  # noqa: BLE001 - one line for the user, the rest behind --verbose
        error = _dataset_failure(args, exc, known=DatasetError)
        print(json.dumps({"schema": "coperceive-cluster-scene-status-1", "error": error}, indent=2))
        raise SystemExit(1) from None
    print(json.dumps(status, indent=2))
    # Exit 2 for this run's own failed scenes only: an array task prepares one
    # scene, and another task's failure in the shared cache is not its own.
    wanted = set(scenes) if scenes else None
    if any(
        scene["state"] == "failed" and (wanted is None or scene["scene_id"] in wanted)
        for scene in status.get("scenes", [])
    ):
        raise SystemExit(2)


def _dataset_stream(args: argparse.Namespace) -> None:
    from coperceive.remote_view.stream import StreamError, main

    try:
        main(args.root)
    except StreamError as exc:
        print(f"coperceive dataset stream: {exc}", file=sys.stderr)
        raise SystemExit(2) from None


def _dataset_previews(args: argparse.Namespace) -> None:
    import json

    from coperceive.camera_images import PREVIEWS_SCHEMA, CameraImageError, previews_usage

    try:
        document = previews_usage(args.cache_root, remove=args.remove)
    except Exception as exc:  # noqa: BLE001 - one line for the user, the rest behind --verbose
        error = _dataset_failure(args, exc, known=CameraImageError)
        print(json.dumps({"schema": PREVIEWS_SCHEMA, "error": error}, indent=2))
        raise SystemExit(1) from None
    print(json.dumps(document, indent=2))


def _dataset_status(args: argparse.Namespace) -> None:
    import json

    from coperceive.cluster_datasets import DatasetError, dataset_status_document

    try:
        status = dataset_status_document(args.cache, with_live_claims=args.live_claims)
    except Exception as exc:  # noqa: BLE001 - one line for the user, the rest behind --verbose
        error = _dataset_failure(args, exc, known=DatasetError)
        print(json.dumps({"schema": "coperceive-cluster-scene-status-1", "error": error}, indent=2))
        raise SystemExit(1) from None
    print(json.dumps(status, indent=2))


def _dataset_detect(args: argparse.Namespace) -> None:
    import json

    from coperceive.cluster_datasets import DatasetError, detect_cluster_dataset

    try:
        result = detect_cluster_dataset(args.path, max_scenes=args.max_scenes)
    except Exception as exc:  # noqa: BLE001 - one line for the user, the rest behind --verbose
        result = {
            "schema": "coperceive-cluster-detect-1",
            "status": "error",
            "reason": _dataset_failure(args, exc, known=DatasetError),
        }
        print(json.dumps(result, indent=2))
        raise SystemExit(1) from None
    print(json.dumps(result, indent=2))


def _dataset_index(args: argparse.Namespace) -> None:
    import json
    from contextlib import nullcontext

    from coperceive.progress_json import ProgressStream

    # With --progress-json, say "started" before the heavy imports below (numpy alone
    # took 25 s on a busy login node), and keep saying "loading" while they run.
    stream = ProgressStream() if args.progress_json else None
    if stream is not None:
        stream.started()
    with stream.loading() if stream is not None else nullcontext():
        from coperceive.cluster_datasets import DatasetError, index_cluster_dataset

    try:
        result = index_cluster_dataset(
            args.adapter,
            args.raw_root,
            max_scenes=args.max_scenes,
            max_entries=args.max_entries,
            timeout_s=args.timeout,
            split=args.split,
            progress=stream.emit if stream is not None else None,
        )
    except Exception as exc:  # noqa: BLE001 - one line for the user, the rest behind --verbose
        error = _dataset_failure(args, exc, known=DatasetError)
        document = {"schema": "coperceive-cluster-index-1", "status": "error", "error": error}
        if stream is not None:
            stream.result(document)
        else:
            print(json.dumps(document, indent=2))
        raise SystemExit(1) from None
    if stream is not None:
        stream.result(result)
    else:
        print(json.dumps(result, indent=2))


def _dataset_stats(args: argparse.Namespace) -> None:
    import time

    from coperceive.dataset_stats.compute import dataset_stats, stats_target
    from coperceive.dataset_stats.spec import DatasetStatsError, dump_stats, write_text

    root = Path(args.root)
    started = time.perf_counter()
    try:
        out = stats_target(root, None if args.out is None else Path(args.out))
        document = dataset_stats(root, label=args.label)
        write_text(out, dump_stats(document))
    except DatasetStatsError as exc:
        print(f"coperceive dataset stats: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
    totals = cast(dict[str, int], document["totals"])
    unreadable = cast(list[dict[str, str]], document["unreadable"])
    print(f"wrote {out}")
    print(
        f"scenes {totals['scenes']} samples {totals['samples']} agents {totals['agents']} "
        f"boxes {totals['boxes']} unreadable {len(unreadable)} "
        f"in {time.perf_counter() - started:.1f} s"
    )
    if unreadable:
        names = ", ".join(f"{row['folder']} ({row['error']})" for row in unreadable)
        print(
            f"coperceive dataset stats: could not read {len(unreadable)} of "
            f"{len(unreadable) + totals['scenes']} scene folders, so the statistics leave "
            f"them out: {names}. Run `coperceive validate {root}` to see each error, or "
            "prepare those scenes again.",
            file=sys.stderr,
        )


def _dataset_diff(args: argparse.Namespace) -> None:
    from coperceive.dataset_stats.compare import compare_stats, dump_diff, load_stats, stats_file
    from coperceive.dataset_stats.report import render_html
    from coperceive.dataset_stats.spec import DatasetStatsError, write_text

    if args.html is None and args.json is None:
        print(
            "coperceive dataset diff: nothing to write. Pass --html FILE, --json FILE or both.",
            file=sys.stderr,
        )
        raise SystemExit(2)
    outputs = [Path(path) for path in (args.html, args.json) if path is not None]
    inputs = [stats_file(Path(path)) for path in args.stats]
    if any(
        _same_file(output, other)
        for index, output in enumerate(outputs)
        for other in [*inputs, *outputs[index + 1 :]]
    ):
        print(
            "coperceive dataset diff: an output would replace a statistics file being compared "
            "or the other output. Pass --html and --json files of their own.",
            file=sys.stderr,
        )
        raise SystemExit(2)
    try:
        diff = compare_stats([load_stats(Path(path)) for path in args.stats])
        if args.json is not None:
            write_text(Path(args.json), dump_diff(diff))
            print(f"wrote {args.json}")
        if args.html is not None:
            write_text(Path(args.html), render_html(diff))
            print(f"wrote {args.html}")
    except DatasetStatsError as exc:
        print(f"coperceive dataset diff: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
    differing = cast(list[str], diff["differing"])
    print(f"datasets {len(args.stats)} differing parts {len(differing)}")


def _dataset_app(args: argparse.Namespace) -> None:
    from coperceive.dataset_stats.app import answer
    from coperceive.dataset_stats.spec import DatasetStatsError

    if args.request == "list" and args.folder:
        print(
            "coperceive dataset app: list takes no --folder. Leave --folder out, or ask for a "
            "report.",
            file=sys.stderr,
        )
        raise SystemExit(2)
    try:
        reply = answer(Path(args.root), args.request, args.folder)
    except DatasetStatsError as exc:
        print(f"coperceive dataset app: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
    # ASCII only, so the answer reads the same whatever encoding the app's pipe has.
    print(json.dumps(reply))


def _same_file(first: Path, second: Path) -> bool:
    """One file by its resolved path or, when both exist, by the file system: this also
    finds a hard link, and a name in other letter case where the file system ignores case."""
    if first.resolve() == second.resolve():
        return True
    try:
        return os.path.samefile(first, second)
    except OSError:
        return False


def _dataset_catalog(_args: argparse.Namespace) -> None:
    import json

    from coperceive.catalog import load_catalog

    print(json.dumps(load_catalog(), indent=2))


def _dataset_dry_run(args: argparse.Namespace) -> None:
    import json

    from coperceive.catalog import dry_run_preset

    result = dry_run_preset(args.dataset, args.preset, Path(args.dest))
    print(json.dumps(result, indent=2))


def _dataset_download(args: argparse.Namespace) -> None:
    from coperceive.catalog import run_dataset_job

    run_dataset_job(args.dataset, args.preset, Path(args.dest), accept_terms=args.accept_terms)


def _schema(_args: argparse.Namespace) -> None:
    from coperceive.model import SCHEMA_VERSION

    print(SCHEMA_VERSION)


# The desktop app checks for these before it runs a cluster command; a build
# without the `capabilities` command at all predates them.
# cluster-datasets-2: dataset detect/index/prepare/status, numpy-tagged
# OPV2V/V2XSet records, per-scene index errors.
# cluster-datasets-3: index/prepare --split.
# cluster-datasets-4: prepare --images originals|previews, dataset previews.
# cluster-datasets-5: dataset stream (viewing over SSH, no Slurm job).
# cluster-datasets-6: dataset status --live-claims ("Prepare remaining").
# cluster-progress-1: dataset index and remote scan --progress-json (NDJSON
# coperceive-progress-1 lines, coperceive/progress_json.py).
# remote-scan-shallow-1: remote scan --shallow (one level, child counts unknown).
CAPABILITIES = (
    "cluster-datasets-2",
    "cluster-datasets-3",
    "cluster-datasets-4",
    "cluster-datasets-5",
    "cluster-datasets-6",
    "cluster-progress-1",
    "remote-scan-shallow-1",
)


def _capabilities(_args: argparse.Namespace) -> None:
    import json

    from coperceive._version import version as package_version

    version = package_version()
    document = {
        "schema": "coperceive-capabilities-1",
        "version": version,
        "capabilities": list(CAPABILITIES),
        "install": _install_facts(_package_location()),
    }
    print(json.dumps(document))


def _package_location() -> Path:
    """The directory that holds the ``coperceive`` package: a checkout's root, or
    site-packages. The same directory the app's older-build probe prints as LOCATION."""
    return Path(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _os_path_text(path: Path) -> str:
    """A file-system path as the app reads a folder name: the path's own bytes as UTF-8.

    Python decodes ``__file__`` with the locale's encoding, so under an ISO-8859-1 locale
    the UTF-8 folder ``home ü`` arrives as ``home Ã¼``, a folder that does not exist, and
    the app's update command would name it. The path's bytes (:func:`os.fsencode`) decoded
    as UTF-8 give the name back, as ``coperceive cluster update`` reads its own values. A
    byte that is not UTF-8 is reported as U+FFFD, as the app reads any other output that is
    not UTF-8: the lone surrogate escape ``json.dumps`` would otherwise write for it makes
    the app's JSON reader drop the whole ``capabilities`` document.
    """
    return os.fsencode(str(path)).decode("utf-8", "replace")


def _install_facts(location: Path) -> dict[str, object]:
    """How this copy is installed, for the app's update hint. Reads files only.

    ``location`` is reported by :func:`_os_path_text`. ``editable`` and ``direct_url`` come
    from the distribution's PEP 610 ``direct_url.json``: ``direct_url`` is that file's JSON
    on one line (its ``url`` and, for a pip install from git, ``vcs_info``), ``editable``
    its ``dir_info.editable``. Both are None when no ``coperceive`` distribution is
    installed (a checkout on PYTHONPATH); an install without the file has
    ``editable`` False. ``git`` is :func:`_git_head` of ``location``.
    """
    editable: bool | None = None
    direct_url: str | None = None
    installed, text = _direct_url_text()
    if installed:
        editable = False
        if text:
            try:
                parsed: object = json.loads(text)
            except ValueError:
                parsed = None
            if isinstance(parsed, dict):
                payload = cast(dict[str, object], parsed)
                direct_url = json.dumps(payload, separators=(",", ":"), sort_keys=True)
                dir_info = payload.get("dir_info")
                if isinstance(dir_info, dict):
                    editable = cast(dict[str, object], dir_info).get("editable") is True
    return {
        "location": _os_path_text(location),
        "editable": editable,
        "git": _git_head(location),
        "direct_url": direct_url,
    }


def _direct_url_text() -> tuple[bool, str | None]:
    """Whether a ``coperceive`` distribution is installed, and its ``direct_url.json``."""
    from coperceive._version import dist_info

    folder = dist_info()
    if folder is not None:
        try:
            return True, (Path(folder) / "direct_url.json").read_text(encoding="utf-8")
        except (FileNotFoundError, IsADirectoryError, PermissionError):  # as importlib.metadata
            return True, None
    from importlib import metadata  # loaded here: it costs seconds on a network file system

    try:
        return True, metadata.distribution("coperceive").read_text("direct_url.json")
    except metadata.PackageNotFoundError:
        return False, None


def _git_head(location: Path) -> dict[str, str | None] | None:
    """``{"commit", "ref"}`` of the git checkout at ``location``, read from its files.

    No git process: ``.git`` (a directory, or a worktree's file naming its gitdir),
    ``HEAD``, the loose ref, then ``packed-refs`` (a worktree's refs live in its
    ``commondir``). ``ref`` is the branch name, as ``git rev-parse --abbrev-ref HEAD``
    prints it (``HEAD`` when detached); ``commit`` is the full sha, None when the ref
    cannot be resolved. None when ``location`` is not a checkout or it cannot be read.
    """
    dot_git = location / ".git"
    try:
        if dot_git.is_file():
            pointer = dot_git.read_text(encoding="utf-8").strip()
            if not pointer.startswith("gitdir:"):
                return None
            git_dir = location / pointer.removeprefix("gitdir:").strip()
        elif dot_git.is_dir():
            git_dir = dot_git
        else:
            return None
        head = (git_dir / "HEAD").read_text(encoding="utf-8").strip()
        common = git_dir
        if (git_dir / "commondir").is_file():
            common = git_dir / (git_dir / "commondir").read_text(encoding="utf-8").strip()
        if not head.startswith("ref:"):
            return {"commit": head or None, "ref": "HEAD"}
        name = head.removeprefix("ref:").strip()
        ref = name.removeprefix("refs/heads/")
        for base in (git_dir, common):
            loose = base / name
            if loose.is_file():
                return {"commit": loose.read_text(encoding="utf-8").strip() or None, "ref": ref}
        packed = common / "packed-refs"
        if packed.is_file():
            for line in packed.read_text(encoding="utf-8").splitlines():
                sha, _, packed_name = line.partition(" ")
                if packed_name.strip() == name and not line.startswith(("#", "^")):
                    return {"commit": sha, "ref": ref}
        return {"commit": None, "ref": ref}
    except (OSError, UnicodeDecodeError):
        return None


def _download_griffin(args: argparse.Namespace) -> None:
    import importlib

    module = importlib.import_module("coperceive.griffin.commands")
    module.download_command(args)  # type: ignore[attr-defined]


def _convert_griffin(args: argparse.Namespace) -> None:
    import importlib

    module = importlib.import_module("coperceive.griffin.commands")
    module.convert_command(args)  # type: ignore[attr-defined]


def _token_file_error(token_file: str, problem: str) -> SystemExit:
    print(f"--token-file {token_file} {problem}", file=sys.stderr)
    return SystemExit(2)


def _read_posix_token_file(token_file: str) -> str:
    """The token file's text, checked on the open file itself.

    The file must be a regular file (not a symbolic link) owned by this user
    with no group or other permission bits: in a shared directory another user
    could otherwise swap in a 0600 file of their own between write and read.
    """
    token_path = Path(token_file)
    if token_path.is_symlink():
        raise _token_file_error(token_file, "is a symbolic link; pass the file itself")
    if not token_path.is_file():
        raise _token_file_error(token_file, "is not a file")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        descriptor = os.open(token_path, flags)
    except OSError as exc:
        raise _token_file_error(token_file, f"cannot be read: {exc.strerror}") from exc
    with os.fdopen(descriptor, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise _token_file_error(token_file, "is not a file")
        if info.st_uid != os.geteuid():
            raise _token_file_error(
                token_file, f"is owned by uid {info.st_uid}, not by you (uid {os.geteuid()})"
            )
        mode = info.st_mode & 0o777
        if (mode & 0o077) != 0:
            raise _token_file_error(
                token_file, f"has loose permissions {oct(mode)} (must be mode 0600 or 0400)"
            )
        return handle.read().decode("utf-8")


def _read_windows_token_file(token_file: str) -> str:
    token_path = Path(token_file)
    if not token_path.is_file():
        raise _token_file_error(token_file, "is not a file")
    try:
        import subprocess

        proc = subprocess.run(
            ["icacls", str(token_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0:
            out_lower = proc.stdout.lower()
            forbidden = [
                "everyone",
                "builtin\\users",
                "nt authority\\authenticated users",
            ]
            for f in forbidden:
                if f in out_lower:
                    raise _token_file_error(token_file, f"has loose permissions allowing {f}")
    except Exception:
        pass
    return token_path.read_text(encoding="utf-8")


def _resolve_token(args: argparse.Namespace) -> str | None:
    token: str | None = None
    if getattr(args, "token_file", None) is not None:
        if os.name != "nt":
            text = _read_posix_token_file(args.token_file)
        else:
            text = _read_windows_token_file(args.token_file)
        token = text.strip()
        if not token:
            # An empty file must not turn into "no token", the anonymous mode.
            raise _token_file_error(args.token_file, "is empty")
    elif "COPERCEIVE_TOKEN" in os.environ and os.environ["COPERCEIVE_TOKEN"].strip():
        token = os.environ["COPERCEIVE_TOKEN"].strip()
    elif getattr(args, "token", None):
        import warnings

        warnings.warn(
            "Passing --token on argv is deprecated for security (visible in ps on shared nodes); "
            "use COPERCEIVE_TOKEN or --token-file instead.",
            DeprecationWarning,
            stacklevel=2,
        )
        token = args.token
    return token


def resolve_token(args: argparse.Namespace) -> str | None:
    """The bearer token by the rules of ``coperceive serve``: ``--token-file`` (checked as
    above), else ``COPERCEIVE_TOKEN``, else the deprecated ``--token``; None for none."""
    return _resolve_token(args)


def _serve(args: argparse.Namespace) -> None:
    token = _resolve_token(args)
    if args.host not in _LOOPBACK and not token:
        print("refusing to bind a non-loopback host without a token", file=sys.stderr)
        raise SystemExit(2)
    if args.static is not None and not (Path(args.static) / "index.html").is_file():
        print(f"--static {args.static} has no index.html", file=sys.stderr)
        raise SystemExit(2)
    if args.port_file is not None and not Path(args.port_file).parent.is_dir():
        print(f"--port-file {args.port_file}: its directory does not exist", file=sys.stderr)
        raise SystemExit(2)
    for media in args.media_root:
        if not Path(media).is_dir():
            print(f"--media-root {media} is not a directory", file=sys.stderr)
            raise SystemExit(2)
    from coperceive.viewdata import dataset_root_error

    stream_argv: list[str] | None = None
    if args.remote_stream_argv:
        import json

        parsed: object = json.loads(args.remote_stream_argv)
        items: list[object] = list(cast(list[object], parsed)) if isinstance(parsed, list) else []
        if not items or not all(isinstance(item, str) for item in items):
            print("--remote-stream-argv must be a JSON list of strings", file=sys.stderr)
            raise SystemExit(2)
        stream_argv = [str(item) for item in items]
        Path(args.root).mkdir(parents=True, exist_ok=True)
    root_error = None if stream_argv else dataset_root_error(Path(args.root))
    if root_error is not None:
        print(root_error, file=sys.stderr)
        raise SystemExit(2)
    import importlib

    if getattr(args, "exit_on_stdin_eof", False):
        import os as _os
        import signal as _signal
        import threading as _threading

        def _watch_parent_stdin() -> None:
            try:
                while True:
                    chunk = sys.stdin.buffer.read(1)
                    if not chunk:
                        break
            except Exception:
                pass
            try:
                _os.kill(_os.getpid(), _signal.SIGTERM)
            except Exception:
                pass
            _threading.Timer(1.0, _os._exit, args=(0,)).start()

        _threading.Thread(
            target=_watch_parent_stdin,
            name="parent-stdin-watchdog",
            daemon=True,
        ).start()

    module = importlib.import_module("coperceive.app.serve")
    run = module.run  # type: ignore[attr-defined]
    run(
        host=args.host,
        port=args.port,
        root=args.root,
        token=token,
        root_path=args.root_path,
        maps=args.maps,
        predictions=args.predictions,
        static=args.static,
        media_roots=tuple(args.media_root),
        allow_origin=args.allow_origin,
        remote_stream_argv=stream_argv,
        remote_cache_dir=args.remote_cache_dir,
        remote_cache_bytes=args.remote_cache_bytes,
        bundle_info=args.bundle_info,
        heartbeat_file=args.heartbeat_file,
        port_file=args.port_file,
    )


if __name__ == "__main__":
    main()
