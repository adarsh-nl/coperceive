# SPDX-License-Identifier: Apache-2.0
"""``coperceive repro export|check|capture-env``."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from pathlib import Path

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
        "the job spec, unless --allow-no-job-spec is given and the run has no job spec. "
        "Nothing is written when the capsule fails its own check.",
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
    export.add_argument(
        "--allow-no-job-spec",
        action="store_true",
        help="With --capsule: when the run has no job spec beside its job script (a run the "
        "desktop app submitted, or one planned before job specs existed), write the capsule "
        "with job set to null instead of refusing. Such a capsule describes the run and cannot "
        "be run again. --time-limit, --gpus and --memory then record the scheduler request; a "
        "job spec that is there is still used and its request wins.",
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


def _capture(args: argparse.Namespace) -> None:
    dest = Path(str(args.out))
    capture_environment(dest)
    print(f"wrote {dest}")
