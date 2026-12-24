# SPDX-License-Identifier: Apache-2.0
"""``coperceive repro export|check|capture-env|leaderboard``."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import cast

from coperceive.repro.environment import capture_environment
from coperceive.repro.export import (
    ExportRequest,
    check_card,
    export_card,
    render_markdown,
    write_card,
)
from coperceive.repro.schema import ReproError


def add_parser(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:  # type: ignore[type-arg]
    repro = sub.add_parser(
        "repro",
        help="Export or check a reproducibility card for a run.",
    )
    commands = repro.add_subparsers(dest="repro_command", required=True)

    export = commands.add_parser(
        "export",
        help="Write a repro card for one local evaluation or one saved server-profile run.",
    )
    export.add_argument("run_id", help="Predictions run id, or the saved plan id.")
    export.add_argument("--out", default=None, help="Where to write the card JSON.")
    export.add_argument(
        "--stdout",
        action="store_true",
        help="Print the card JSON to stdout. Used by the desktop app.",
    )
    export.add_argument("--root", default=None, help="Directory of scene directories.")
    export.add_argument(
        "--predictions",
        default=None,
        help="Predictions root. Default: ROOT/predictions.",
    )
    export.add_argument(
        "--profile",
        default=None,
        help="Server profile JSON. The plan and the run live under its results folder.",
    )
    export.add_argument("--markdown", default=None, help="Also write a short Markdown companion.")
    export.add_argument("--time-limit", default=None, help="Scheduler time the job requested.")
    export.add_argument(
        "--gpus",
        default=None,
        help="Scheduler GPU request, such as a GRES string.",
    )
    export.add_argument("--memory", default=None, help="Scheduler memory the job requested.")
    export.add_argument(
        "--capsule",
        action="store_true",
        help="Write a capsule (repro card version 2) instead: the run, the job spec planning "
        "wrote beside its job script, fingerprints of its boxes, scenes listing and "
        "checkpoint, and its pooled scores. Needs --root; the scheduler request comes from "
        "the job spec. Nothing is written when the capsule fails its own check.",
    )
    export.add_argument(
        "--job-spec",
        default=None,
        help="With --capsule: the job spec, when it is not PREDICTIONS/.slurm/RUN_ID.job.json. "
        "The scenes listing is read from beside it.",
    )
    export.add_argument(
        "--checkpoint",
        default=None,
        help="With --capsule: a copy of the checkpoint file the run loaded, when it is not at "
        "the path the run recorded (a cluster job loads a copy in its scratch folder). Its md5 "
        "must equal the one the run recorded.",
    )
    export.set_defaults(func=_guard(_export))

    check = commands.add_parser(
        "check",
        help="Validate a repro card: schema, secrets, and the predictions hash when asked.",
    )
    check.add_argument("card", help="Path to a repro card JSON file.")
    check.add_argument(
        "--run-dir",
        default=None,
        help="Run directory. Recomputes the sha256 of predictions.jsonl.",
    )
    check.add_argument(
        "--predictions",
        default=None,
        help="Predictions root. Compares embedded scores with each scene's metrics.json, or a "
        "capsule's pooled summary with the scores built again from the run folder.",
    )
    check.add_argument(
        "--run-id",
        default=None,
        help="Run id under --predictions. Required when --predictions is set.",
    )
    check.set_defaults(func=_guard(_check))

    capture = commands.add_parser(
        "capture-env",
        help="Write environment.json for this process (python, packages, GPU summary).",
    )
    capture.add_argument("--out", required=True, help="Path of environment.json.")
    capture.set_defaults(func=_guard(_capture))

    board = commands.add_parser(
        "leaderboard",
        help="Prepare and check capsules for the leaderboard, and write its board.json.",
    )
    steps = board.add_subparsers(dest="leaderboard_command", required=True)
    board_prepare = steps.add_parser(
        "prepare",
        help="Write the leaderboard form of a capsule: no job, scheduler request, module, "
        "path or job number of your site, and no scene names (their count and hash stay).",
    )
    board_prepare.add_argument("capsule", help="A capsule written by repro export --capsule.")
    board_prepare.add_argument(
        "--out",
        required=True,
        help="Where to write: a folder (made when missing) gets FOLDER/<id>.json; a name that "
        "ends in .json is the file itself.",
    )
    board_prepare.set_defaults(func=_guard(_leaderboard_prepare))
    board_check = steps.add_parser(
        "check",
        help="Check one leaderboard capsule, or a leaderboard folder: every file in its "
        "capsules folder, and that its board.json is the one build writes.",
    )
    board_check.add_argument("path", help="A leaderboard capsule, or a leaderboard folder.")
    board_check.set_defaults(func=_guard(_leaderboard_check))
    board_build = steps.add_parser(
        "build",
        help="Check every capsule of a leaderboard folder and write FOLDER/board.json, which "
        "the site build renders.",
    )
    board_build.add_argument("folder", help="The leaderboard folder (site/leaderboard).")
    board_build.set_defaults(func=_guard(_leaderboard_build))


def _guard(action: Callable[[argparse.Namespace], None]) -> Callable[[argparse.Namespace], None]:
    def run(args: argparse.Namespace) -> None:
        try:
            action(args)
        except ReproError as exc:
            print(str(exc), file=sys.stderr)
            raise SystemExit(1) from None

    return run


def _export(args: argparse.Namespace) -> None:
    if not args.out and not args.stdout:
        raise ReproError("Pass --out to write the card, or --stdout to print it.")
    if args.predictions and not args.root and not args.profile:
        raise ReproError("--predictions is used with --root.")
    if args.capsule:
        card = _capsule(args)
    elif args.job_spec or args.checkpoint:
        raise ReproError("--job-spec and --checkpoint are used with --capsule.")
    else:
        card = _card(args)
    _write(args, card)


def _capsule(args: argparse.Namespace) -> dict[str, object]:
    from coperceive.repro.capsule_export import CapsuleRequest, export_capsule

    if args.profile or not args.root:
        raise ReproError(
            "--capsule reads a finished run on this machine: pass --root (and --predictions "
            "when the runs live elsewhere) instead of --profile."
        )
    if args.time_limit or args.gpus or args.memory:
        raise ReproError(
            "--capsule takes the scheduler request from the job spec: leave out --time-limit, "
            "--gpus and --memory."
        )
    return export_capsule(
        CapsuleRequest(
            run_id=str(args.run_id),
            scenes_root=Path(str(args.root)),
            predictions_root=None if args.predictions is None else Path(str(args.predictions)),
            job_spec=None if args.job_spec is None else Path(str(args.job_spec)),
            checkpoint=None if args.checkpoint is None else Path(str(args.checkpoint)),
        )
    )


def _card(args: argparse.Namespace) -> dict[str, object]:
    return export_card(
        ExportRequest(
            run_id=str(args.run_id),
            scenes_root=None if args.root is None else Path(str(args.root)),
            predictions_root=None if args.predictions is None else Path(str(args.predictions)),
            profile_path=None if args.profile is None else Path(str(args.profile)),
            time_limit=None if args.time_limit is None else str(args.time_limit),
            gpus=None if args.gpus is None else str(args.gpus),
            memory=None if args.memory is None else str(args.memory),
        )
    )


def _write(args: argparse.Namespace, card: dict[str, object]) -> None:
    if args.out:
        dest = Path(str(args.out))
        write_card(card, dest)
        print(f"wrote {dest}")
    if args.markdown:
        markdown = Path(str(args.markdown))
        markdown.parent.mkdir(parents=True, exist_ok=True)
        markdown.write_text(render_markdown(card), encoding="utf-8")
        print(f"wrote {markdown}")
    if args.stdout:
        sys.stdout.write(json.dumps(card, indent=2, sort_keys=True, allow_nan=False) + "\n")


def _check(args: argparse.Namespace) -> None:
    path = Path(str(args.card))
    try:
        loaded: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ReproError(f"Could not read the card: {exc}") from exc
    if args.predictions and not args.run_id:
        raise ReproError("Pass --run-id with --predictions so the scene scores can be found.")
    problems = check_card(
        loaded,
        run_dir=None if args.run_dir is None else Path(str(args.run_dir)),
        predictions=None if args.predictions is None else Path(str(args.predictions)),
        run_id=None if args.run_id is None else str(args.run_id),
    )
    if problems:
        print(problems[0], file=sys.stderr)
        raise SystemExit(1)
    print(f"checked {path}")


def _leaderboard_prepare(args: argparse.Namespace) -> None:
    from coperceive.repro.leaderboard import prepare, read_capsule, write_capsule

    capsule, _, problem = read_capsule(Path(str(args.capsule)))
    if problem:
        raise ReproError(f"{args.capsule}: {problem}")
    dest = write_capsule(prepare(capsule), Path(str(args.out)))
    print(f"wrote {dest}")


def _leaderboard_check(args: argparse.Namespace) -> None:
    from coperceive.repro.leaderboard import (
        board_problems,
        capsule_problems,
        check_folder,
        read_capsule,
    )

    path = Path(str(args.path))
    if path.is_dir():
        entries, problems = check_folder(path)
        problems = problems or board_problems(path, entries)
        done = f"checked {_count(len(entries), 'capsule')} in {path}; board.json is current"
    else:
        capsule, _, problem = read_capsule(path)
        problems = [problem] if problem else capsule_problems(capsule)
        problems = [f"{path}: {item}" for item in problems]
        done = f"checked {path}: it may be listed"
    _report(problems)
    print(done)


def _leaderboard_build(args: argparse.Namespace) -> None:
    from coperceive.repro.leaderboard import BOARD_FILE, board_text, build_board, check_folder

    folder = Path(str(args.folder))
    if not folder.is_dir():
        raise ReproError(
            f"{folder} is not a folder. Pass the leaderboard folder (site/leaderboard)."
        )
    entries, problems = check_folder(folder)
    _report(problems)
    board = build_board(entries)
    dest = folder / BOARD_FILE
    dest.write_text(board_text(board), encoding="utf-8")
    tables = len(cast(list[object], board["tables"]))
    print(f"wrote {dest} ({_count(len(entries), 'capsule')} in {_count(tables, 'table')})")


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}{'' if number == 1 else 's'}"


def _report(problems: list[str]) -> None:
    """Every problem on its own line on stderr, then exit 1; nothing when there is none."""
    if problems:
        for problem in problems:
            print(problem, file=sys.stderr)
        raise SystemExit(1)


def _capture(args: argparse.Namespace) -> None:
    dest = Path(str(args.out))
    capture_environment(dest)
    print(f"wrote {dest}")
