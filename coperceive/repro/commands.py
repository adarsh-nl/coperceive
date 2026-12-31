# SPDX-License-Identifier: Apache-2.0
"""``coperceive repro export|check|rerun|capture-env|leaderboard``."""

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
        help="Export or check a reproducibility card for a run, or plan a capsule's job again.",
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
        "the job spec, unless --allow-no-job-spec is given and the run has no job spec. "
        "Nothing is written when the capsule fails its own check.",
    )
    export.add_argument(
        "--job-spec",
        default=None,
        help="With --capsule: the job spec, when it is not PREDICTIONS/.slurm/RUN_ID.job.json "
        "(for a task of a job array, that array's own file there). The scenes listing is read "
        "from beside it.",
    )
    export.add_argument(
        "--checkpoint",
        default=None,
        help="With --capsule: a copy of the checkpoint file the run loaded, when it is not at "
        "the path the run recorded (a cluster job loads a copy in its scratch folder). Its md5 "
        "must equal the one the run recorded.",
    )
    export.add_argument(
        "--allow-no-job-spec",
        action="store_true",
        help="With --capsule: when the run has no job spec beside its job script (planned "
        "before job specs existed, or with a value a job spec cannot hold), write the capsule "
        "with job set to null instead of refusing. Such a capsule describes the run and cannot "
        "be run again. The same holds for a task of a job array whose files cannot be shown to "
        "be the ones that ran: the array kept no job specs, was planned again since, or its "
        "record is gone or holds no job number. --time-limit, --gpus and --memory then record "
        "the scheduler request; a job spec that is there is still used and its request wins. "
        "A run made with --repair always needs its job spec, which alone names the repair.",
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

    rerun = commands.add_parser(
        "rerun",
        help="Plan the cluster job of a capsule again, and submit it only with --submit.",
        description="Write the Slurm job script of a capsule's run again, from its job spec: "
        "bind each path name the capsule records with --bind, compare the fingerprints it "
        "records of the job's inputs with the bound files before anything is written (the "
        "plugin manifest, the checkpoint's sha256 and md5, the scenes listing and dataset "
        "file, the evaluation preset and config, the coperceive commit), and render the job "
        "as coperceive model run --slurm does, with the time limit and its estimate taken from "
        "the capsule. The same bindings and the same run id give the same script, byte for "
        "byte. The capsule of a run that was one task of a job array gives a single job that "
        "runs that one cell. A note says when the bound coperceive is at another commit than "
        "the one that made the capsule's run, or when either had changes that are not in its "
        "commit; it refuses nothing. The command is for running a model's job again on the "
        "cluster; coperceive export rerun is something else: it writes a file for the Rerun "
        "viewer.",
    )
    rerun.add_argument("capsule", help="Path to a capsule (repro card version 2) with a job.")
    rerun.add_argument(
        "--bind",
        action="append",
        default=[],
        metavar="NAME=PATH",
        help="The path on this machine for one name of the capsule's job, for example "
        "scenes=/data/scenes. Repeat it for every name; a missing name is refused and listed.",
    )
    rerun.add_argument(
        "--run-id",
        default=None,
        help="Run id of the new run. Default: the capsule's run id with -rerun-N added, the "
        "first one that names no run and no file of a plan under the bound out folder.",
    )
    rerun.add_argument(
        "--accept-changed",
        action="append",
        default=[],
        metavar="NAME",
        help="Plan the job although what is bound to NAME does not match what the capsule "
        "records; NAME is a binding, evaluation for how the job scores the run, or repair for "
        "the job's repair method (its version and checked options). Each change is printed and "
        "written into the new run's rerun record.",
    )
    rerun.add_argument(
        "--submit",
        action="store_true",
        help="Submit the written script with sbatch. Without it nothing is submitted. "
        "Refused when a folder of the run id already exists under the bound out folder.",
    )
    rerun.set_defaults(func=_guard(_rerun))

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
        "capsules folder, the ids maintainers.json lists as the maintainers' own runs, and that "
        "its board.json is the one build writes.",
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
    elif args.allow_no_job_spec:
        raise ReproError("--allow-no-job-spec is used with --capsule.")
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
    if (args.time_limit or args.gpus or args.memory) and not args.allow_no_job_spec:
        raise ReproError(
            "--capsule takes the scheduler request from the job spec: leave out --time-limit, "
            "--gpus and --memory, or add --allow-no-job-spec for a run that has no job spec."
        )
    return export_capsule(
        CapsuleRequest(
            run_id=str(args.run_id),
            scenes_root=Path(str(args.root)),
            predictions_root=None if args.predictions is None else Path(str(args.predictions)),
            job_spec=None if args.job_spec is None else Path(str(args.job_spec)),
            checkpoint=None if args.checkpoint is None else Path(str(args.checkpoint)),
            allow_no_job_spec=bool(args.allow_no_job_spec),
            time_limit=None if args.time_limit is None else str(args.time_limit),
            gpus=None if args.gpus is None else str(args.gpus),
            memory=None if args.memory is None else str(args.memory),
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


def _rerun(args: argparse.Namespace) -> None:
    from coperceive.repro.rerun import (
        RerunRequest,
        parse_bindings,
        plan_rerun,
        submit_rerun,
        write_rerun,
    )

    rerun = plan_rerun(
        RerunRequest(
            capsule=Path(str(args.capsule)),
            bindings=parse_bindings([str(value) for value in args.bind]),
            run_id=None if args.run_id is None else str(args.run_id),
            accept_changed=frozenset(str(value) for value in args.accept_changed),
        )
    )
    files = write_rerun(rerun, will_submit=bool(args.submit))
    print(f"wrote {files.plan.script}")
    if files.plan.job_spec is not None:
        print(f"wrote {files.plan.job_spec}")
    elif files.plan.job_spec_note:
        print(files.plan.job_spec_note)
    print(f"wrote {files.record}")
    print(
        f"--time {rerun.plan.time} pinned from capsule {rerun.capsule_id}, as planned for run "
        f"{rerun.rerun_of}"
    )
    if rerun.same_script:
        print(f"the script is the one capsule {rerun.capsule_id} records, byte for byte")
    for line in rerun.messages():
        print(line, file=sys.stderr)
    print(rerun.plan.script, end="")
    if args.submit:
        print(f"job {submit_rerun(files)}")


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
