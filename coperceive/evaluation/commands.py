# SPDX-License-Identifier: Apache-2.0
"""CLI actions for ``coperceive predictions import`` and ``coperceive eval run|report|compare``,
``coperceive eval presets list|show`` for the built-in evaluation presets,
``coperceive eval contribution plan|report`` (``coperceive/evaluation/contribution.py``) and
``coperceive eval budget`` (``coperceive/evaluation/budget.py``).

The contract is ``docs/spec/predictions.md`` §Import and §``metrics.json``. Every
user-facing failure prints one line to stderr and exits 1; argparse keeps its
own exit 2 for a malformed command line.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import cast

from coperceive.errors import CoperceiveError
from coperceive.evaluation import contribution as agent_contribution
from coperceive.evaluation.box_comparison import build_box_comparison, write_box_comparison
from coperceive.evaluation.breakdown import (
    BREAKDOWNS,
    build_compare,
    render_breakdowns,
    render_multi,
    write_compare,
)
from coperceive.evaluation.config import ConfigError
from coperceive.evaluation.evaluate import EvaluationError, RunReport
from coperceive.evaluation.failure_groups import (
    CAUSES,
    LIST_HELP,
    SCENE_CAUSES,
    GroupEdges,
    Measures,
    check_request,
    load_measures,
    mine_failure_groups,
    render_extras,
)
from coperceive.evaluation.failures import (
    FailureWeights,
    declares_latency,
    mine_failures,
    render_failures,
    weights_from_json,
    write_failures,
)
from coperceive.evaluation.outcomes import (
    DEFAULT_DISTANCE_EDGES,
    DEFAULT_VISIBILITY_EDGES,
    OutcomeRecord,
    load_run_records,
)
from coperceive.evaluation.predictions import (
    BOXES_FILE,
    PredictionBox,
    PredictionError,
    RunMeta,
    check_run_id,
    check_scene_id,
    load_rows,
    predictions_root,
    read_run_meta,
    validate_boxes,
    write_run,
)
from coperceive.evaluation.presets import (
    LIST_FORMAT,
    LIST_VERSION,
    EvalPreset,
    get_preset,
    load_presets,
    preset_document,
    reference_line,
    render_list,
    render_show,
)
from coperceive.evaluation.report import (
    Row,
    collect,
    config_note,
    criterion_of,
    partial_note,
    preset_warning,
    protocol_block,
    protocol_label,
    protocol_of,
    recorded_preparations,
    render_compare,
    render_report,
    run_presets_json,
    scene_warnings,
)
from coperceive.evaluation.requirements import (
    STRICT_FLAG,
    RequirementError,
    RequirementResult,
    contradiction_warning,
    requirement_lines,
)
from coperceive.evaluation.scoring import (
    FAILURE_FILE,
    Scoring,
    config_sha256,
    good_record,
    read_failure,
    read_record,
    score_run,
)
from coperceive.model import Scene
from coperceive.store import read_scene

EVAL_USER_ERRORS = (
    PredictionError,
    ConfigError,
    EvaluationError,
    CoperceiveError,
    ValueError,
    OSError,
)
IMPORTED_NOTE = "imported"


# The bin flags of `eval failures`: flag word, the cause it bins, its GroupEdges field, its edges.
_FAILURE_BINS = (
    ("distance", "distance", "distance_m", "metres from 0, ascending. Default: 0,30,50"),
    ("visibility", "occlusion", "visibility", "fractions inside (0, 1). Default: 0.2,0.6"),
    ("pose", "pose_disagreement", "pose_m", "metres from 0, ascending. Default: 0,0.1,1"),
    ("timing", "timing_gap", "timing_ms", "milliseconds from 0, ascending. Default: 0,1,50"),
)


def add_parser(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:  # type: ignore[type-arg]
    predictions = sub.add_parser(
        "predictions", help="Import model predictions beside schema 1 scenes (ADR 0010)."
    )
    commands = predictions.add_subparsers(dest="predictions_command", required=True)
    importer = commands.add_parser(
        "import", help="Write run.json and one boxes.parquet per scene from JSONL or Parquet."
    )
    importer.add_argument("file", help="A .jsonl or .parquet file with the boxes.parquet columns.")
    importer.add_argument("--run", required=True, help="Run id; the directory name.")
    _root_arguments(importer)
    importer.add_argument(
        "--scene", default=None, help="Scene id for rows without a scene_id column."
    )
    importer.add_argument("--model", default="", help="Free text: name, checkpoint, commit.")
    importer.add_argument("--score-note", required=True, help="What score is (sigmoid, logit...).")
    importer.add_argument(
        "--categories", default=None, help="Comma-separated classes. Default: the classes seen."
    )
    importer.add_argument(
        "--source-note",
        action="append",
        default=[],
        metavar="NAME=TEXT",
        help="A source and its one-line note. Repeatable. Default note: imported.",
    )
    importer.add_argument(
        "--force", action="store_true", help="Overwrite a scene that already has boxes.parquet."
    )
    importer.set_defaults(func=import_command)

    evaluation = sub.add_parser("eval", help="Evaluate and report prediction runs (ADR 0010).")
    eval_commands = evaluation.add_subparsers(dest="eval_command", required=True)
    run = eval_commands.add_parser(
        "run", help="Match a run to ground truth; write matches.parquet and metrics.json."
    )
    run.add_argument("run_id")
    _root_arguments(run)
    run.add_argument("--config", default=None, help="Evaluation config YAML. Default: the spec.")
    run.add_argument(
        "--protocol",
        choices=("default", "legacy"),
        default=None,
        help=(
            "default: per-frame ranking, connected-union ground truth (70 m). legacy: the "
            "v0.1.1 rules, pooled ranking and each agent's own ground truth. Same as the "
            "config key protocol."
        ),
    )
    run.add_argument(
        "--preset",
        default=None,
        metavar="ID",
        help=(
            "Score under a built-in evaluation preset: a named, locked rule set that fixes "
            "every config key and is recorded with the result. `coperceive eval presets list` "
            "prints the ids. A --config or --protocol that says something else is refused. "
            "Each requirement the preset declares (dataset, split, classes, noise, lowest "
            "prediction score) is compared with what run.json records and reported as "
            "matches, contradicts or not reported."
        ),
    )
    run.add_argument(
        STRICT_FLAG,
        action="store_true",
        help=(
            "With --preset: stop before scoring, exit 1, when run.json contradicts a "
            "requirement the preset declares. Without it a contradiction is a warning. A "
            "requirement the run does not report is never an error."
        ),
    )
    run.add_argument("--scenes", default=None, help="Comma-separated scene ids. Default: all.")
    run.set_defaults(func=run_command)

    presets = eval_commands.add_parser(
        "presets",
        help="List and show the built-in evaluation presets (locked rule sets for eval run).",
    )
    preset_commands = presets.add_subparsers(dest="presets_command", required=True)
    listing = preset_commands.add_parser(
        "list", help="Print every built-in evaluation preset: id, hash and title."
    )
    listing.add_argument("--json", action="store_true", help="Print one JSON document instead.")
    listing.set_defaults(func=presets_list_command)
    show = preset_commands.add_parser(
        "show",
        help=(
            "Print one evaluation preset: every locked value with its source, the declared "
            "requirements, and the deviations from the protocol it approximates."
        ),
    )
    show.add_argument("preset_id", metavar="ID", help="An id from `eval presets list`.")
    show.add_argument("--json", action="store_true", help="Print one JSON object instead.")
    show.set_defaults(func=presets_show_command)

    report = eval_commands.add_parser("report", help="Print the Markdown table of one run.")
    report.add_argument("run_id")
    _root_arguments(report)
    report.set_defaults(func=report_command)

    compare = eval_commands.add_parser(
        "compare",
        help="Compare 2 to 4 runs. Two runs keep the b - a table; --by adds breakdowns.",
    )
    compare.add_argument("runs", nargs="+", metavar="RUN", help="Two, three or four run ids.")
    _root_arguments(compare)
    compare.add_argument(
        "--by",
        default=None,
        help="Comma-separated breakdowns: distance, occlusion, agents, class, scene.",
    )
    compare.add_argument(
        "--json",
        default=None,
        help="Write compare.json (schema docs/spec/compare.schema.json) to this path.",
    )
    compare.add_argument(
        "--from-scores",
        action="store_true",
        help="Read outcomes.json or matches only; do not reopen scenes.",
    )
    compare.add_argument(
        "--distance-bins",
        default=None,
        help="Ascending distance edges in metres. Default: 0,30,50.",
    )
    compare.add_argument(
        "--visibility-bins",
        default=None,
        help="Ascending visibility-fraction edges inside (0, 1). Default: 0.2,0.6.",
    )
    compare.add_argument(
        "--box-comparison",
        nargs=2,
        default=None,
        metavar=("SCENE", "PATH"),
        help=(
            "With exactly two runs: also write the box-by-box comparison of one scene "
            "(schema docs/spec/box-comparison.schema.json) to PATH. It reads the stored "
            "outcomes and never opens the scene; the bins are --distance-bins and "
            "--visibility-bins."
        ),
    )
    compare.set_defaults(func=compare_command)

    failures = eval_commands.add_parser(
        "failures", help="Rank the worst frames of a run and tag why each failed."
    )
    failures.add_argument("run_id")
    _root_arguments(failures)
    failures.add_argument(
        "--top", type=int, default=50, help="How many frames to keep. Default 50."
    )
    failures.add_argument(
        "--json",
        nargs="?",
        const="-",
        default=None,
        help="Write failures.json to this path, or print it when the path is omitted.",
    )
    failures.add_argument("--weights", default=None, help="JSON file of badness and tag weights.")
    failures.add_argument(
        "--latency-run",
        default=None,
        help=(
            "A run whose perturbation delays other agents (latency_frames, latency_ms, or a "
            "named agent's time_offset_ms), for the latency-sensitive tag."
        ),
    )
    failures.add_argument(
        "--from-scores",
        action="store_true",
        help=(
            "Read outcomes.json or matches only; do not reopen scenes, except the pose and "
            "box tables for the --group-by causes pose_disagreement and timing_gap."
        ),
    )
    failures.add_argument(
        "--group-by",
        default=None,
        metavar="CAUSES",
        help=(
            "Count every miss and false positive of the whole run, before the --top cut, per "
            f"bucket of these comma-separated causes: {', '.join(CAUSES)}. A cause is a rule "
            f"label, not a causal claim. {' and '.join(SCENE_CAUSES)} read each evaluated "
            "scene's pose and box tables (never its points), also with --from-scores."
        ),
    )
    failures.add_argument(
        "--list",
        default=None,
        metavar="NAME",
        help=(
            f"List frames by a named rule instead of the plain ranking: {LIST_HELP}. "
            "bucket needs its cause in --group-by. fusion-worse compares the fused and the "
            "single output of one agent on that agent's own ground-truth boxes."
        ),
    )
    failures.add_argument(
        "--against",
        default=None,
        metavar="RUN",
        help=(
            "List the frames where this run is worse than RUN: this run's badness minus RUN's "
            "for the same scene, time, agent and source. Both runs must have been evaluated "
            "under one protocol. To see what adding an agent changed, pass the run without it."
        ),
    )
    for flag, cause, _name, edges in _FAILURE_BINS:
        failures.add_argument(
            f"--{flag}-bins",
            default=None,
            metavar="EDGES",
            help=f"Edges of the {cause} buckets: {edges}. Needs {cause} in --group-by.",
        )
    failures.set_defaults(func=failures_command)
    contribution = eval_commands.add_parser(
        "contribution", help="What each agent adds to the ego's result: leave one agent out."
    )
    _contribution_parsers(contribution)
    _budget_parser(eval_commands)


def _budget_parser(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:  # type: ignore[type-arg]
    budget = commands.add_parser(
        "budget", help="Accuracy against measured bytes per frame of 2 or more evaluated runs."
    )
    budget.add_argument("runs", nargs="+", metavar="RUN", help="Run ids, in any order.")
    _root_arguments(budget)
    budget.add_argument(
        "--payload",
        action="append",
        default=[],
        metavar="RUN=KIND",
        help=(
            "What the agents of RUN sent, for a run whose run.json does not say it: features "
            "(intermediate fusion), boxes (late), raw_points (early) or none (a single agent)."
        ),
    )
    budget.add_argument(
        "--threshold",
        type=float,
        metavar="T",
        help="The threshold whose accuracy the plot shows. Default: the display threshold.",
    )
    budget.add_argument(
        "--out",
        metavar="DIR",
        help=(
            "Write communication-budget.json, .csv, .md, .tex, .pdf, .svg and .png into DIR, "
            "in place of those of an earlier report. The plot needs matplotlib."
        ),
    )
    budget.set_defaults(func=budget_command)


def _contribution_parsers(parser: argparse.ArgumentParser) -> None:
    commands = parser.add_subparsers(dest="contribution_command", required=True)
    plan = commands.add_parser(
        "plan",
        help=(
            "Print the leave-one-out runs of an evaluated clean run: per agent, the scenes in "
            "which it cooperates, its fault spec and the exact model run command. Runs nothing."
        ),
    )
    plan.add_argument("run_id", metavar="RUN", help="The clean run: made by model run, no faults.")
    report = commands.add_parser(
        "report",
        help=(
            "Compare a clean run with its leave-one-out runs: box-by-box changes, metrics with "
            "and without each agent, and the net detections each agent adds per frame."
        ),
    )
    report.add_argument("run_id", metavar="CLEAN", help="The clean run.")
    report.add_argument("runs", nargs="+", metavar="RUN", help="Leave-one-out runs, one per agent.")
    for command in (plan, report):
        _root_arguments(command)
        command.add_argument(
            "--manifest",
            default=None,
            metavar="PATH",
            help="The manifest file of the clean run's plugin. Default: the installed plugin.",
        )
    plan.add_argument(
        "--eval-config",
        default=None,
        metavar="PATH",
        help="The evaluation config file the clean run was scored with, if it was scored with one.",
    )
    plan.add_argument(
        "--checkpoint",
        default=None,
        metavar="PATH",
        help=(
            "The checkpoint file the clean run was given, for a model that declares one; its "
            "MD5 must be the one run.json records. Needed when the clean run was a Slurm job: "
            "run.json then records the copy in the job's scratch."
        ),
    )
    plan.set_defaults(func=contribution_plan_command)
    report.add_argument(
        "--moved-m",
        type=float,
        default=agent_contribution.DEFAULT_MOVED_M,
        metavar="M",
        help=(
            "A box of the clean run paired with a box of the run without the agent is moved "
            f"when their centres are more than M metres apart. Default "
            f"{agent_contribution.DEFAULT_MOVED_M}."
        ),
    )
    report.add_argument(
        "--json",
        nargs="?",
        const="-",
        default=None,
        metavar="PATH",
        help="Write the document (docs/spec/contribution.schema.json) to PATH; no PATH prints it.",
    )
    report.add_argument("--csv", default=None, metavar="PATH", help="Write the table as CSV.")
    report.set_defaults(func=contribution_report_command)


def _root_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--root", required=True, help="Directory of scene directories.")
    parser.add_argument(
        "--predictions", default=None, help="Predictions root. Default: ROOT/predictions."
    )


def _guarded(action: Callable[[argparse.Namespace], None], args: argparse.Namespace) -> None:
    try:
        action(args)
    except EVAL_USER_ERRORS as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1) from None


def _scenes_root(args: argparse.Namespace) -> Path:
    root = Path(args.root)
    if not root.is_dir():
        raise PredictionError(f"not a directory: {root}")
    return root


def _override(args: argparse.Namespace) -> Path | None:
    value = args.predictions
    return Path(value) if isinstance(value, str) else None


def _existing_predictions_root(args: argparse.Namespace) -> Path:
    root = _scenes_root(args)
    found = predictions_root(root, _override(args))
    if found is None:
        raise PredictionError(
            f"no predictions root under {root} (no {root / 'predictions'}/<run>/run.json); "
            "pass --predictions"
        )
    return found


def _split(value: object) -> list[str] | None:
    if not isinstance(value, str):
        return None
    return [item.strip() for item in value.split(",") if item.strip()]


# --- predictions import ---------------------------------------------------------------


def import_command(args: argparse.Namespace) -> None:
    _guarded(_import, args)


def _import(args: argparse.Namespace) -> None:
    run_id = check_run_id(args.run)
    root = _scenes_root(args)
    target = _override(args) or root / "predictions"
    rows = _rows_with_scene(load_rows(Path(args.file)), args.scene)
    meta = RunMeta(
        run_id=run_id,
        model=args.model,
        score_note=args.score_note,
        categories=tuple(_split(args.categories) or sorted({box.category for box in rows})),
        sources=_sources(rows, args.source_note),
        created_utc=_now_utc(),
    )
    _validate_against_scenes(root, meta, rows)
    named = (str(args.scene),) if args.scene else ()
    outputs: dict[str, list[tuple[str, str]]] = {}
    if not rows:
        outputs = {name: _empty_scene_outputs(root, meta, name) for name in named}
    scene_ids = write_run(
        target,
        run_id,
        meta,
        rows,
        force=bool(args.force),
        scene_ids=named,
        outputs={name: asked for name, asked in outputs.items() if asked},
    )
    for name, asked in outputs.items():
        if asked:
            told = ", ".join("/".join(output) for output in asked)
            print(f"no box in scene {name}: recorded as an empty result of {told}")
        else:
            print(
                f"note: the file has no box for scene {name}, and whose output is empty is not "
                "certain, so none is recorded. It is certain when the scene has one agent and "
                "--source-note names the source. `eval run` scores this scene only for the "
                "outputs that the run has in other scenes, and reports an error without any",
                file=sys.stderr,
            )
    print(f"wrote {target / run_id}")
    print(f"scenes {len(scene_ids)} rows {len(rows)}")


def _rows_with_scene(rows: Sequence[PredictionBox], scene: object) -> tuple[PredictionBox, ...]:
    """Fill ``scene_id`` from ``--scene``; a row that has neither is an error.

    ``--scene`` and every row's ``scene_id`` pass the scene-id rule here, before
    anything is joined to the scenes root.
    """
    flag = check_scene_id(scene) if isinstance(scene, str) else None
    out: list[PredictionBox] = []
    for i, box in enumerate(rows):
        if box.scene_id is None:
            if flag is None:
                raise PredictionError(f"row {i}: no scene_id column; pass --scene")
            out.append(replace(box, scene_id=flag))
            continue
        try:
            check_scene_id(box.scene_id)
        except PredictionError as error:
            raise PredictionError(f"row {i}: {error}") from None
        if flag is not None and box.scene_id != flag:
            raise PredictionError(f"row {i}: scene_id {box.scene_id!r} is not --scene {flag!r}")
        out.append(box)
    return tuple(out)


def _sources(rows: Sequence[PredictionBox], notes: object) -> tuple[tuple[str, str], ...]:
    """``--source-note NAME=TEXT`` entries, then every other source seen with ``imported``."""
    named: dict[str, str] = {}
    for item in cast(list[object], notes) if isinstance(notes, list) else ():
        text = str(item)
        name, sep, note = text.partition("=")
        if sep == "" or name == "":
            raise PredictionError(f"--source-note {text!r} is not NAME=TEXT")
        if name in named:
            raise PredictionError(f"--source-note names {name!r} twice")
        named[name] = note
    for box in rows:
        named.setdefault(box.source, IMPORTED_NOTE)
    return tuple(named.items())


def _empty_scene_outputs(root: Path, meta: RunMeta, scene_id: str) -> list[tuple[str, str]]:
    """Whose output an imported scene without a row is, when that is certain: the scene's only
    agent with each source ``--source-note`` names. Empty when it is not."""
    agents = _imported_scene(root, scene_id).agents
    return [(agents[0].agent_id, name) for name, _ in meta.sources] if len(agents) == 1 else []


def _imported_scene(root: Path, scene_id: str) -> Scene:
    scene_dir = root / scene_id
    if not (scene_dir / "manifest.json").is_file():
        raise PredictionError(f"scene {scene_id!r} is not a scene under {root}")
    try:
        return read_scene(scene_dir)
    except (KeyError, TypeError) as error:  # a malformed manifest.json
        raise PredictionError(
            f"scene {scene_id!r} under {root} is not readable: {error!r}"
        ) from None


def _validate_against_scenes(root: Path, meta: RunMeta, rows: Sequence[PredictionBox]) -> None:
    """Every row against its scene; the first failure names its file row."""
    scenes: dict[str, Scene] = {}
    for i, box in enumerate(rows):
        scene_id = box.scene_id
        if scene_id is None:  # _rows_with_scene filled it
            raise PredictionError(f"row {i}: no scene_id column; pass --scene")
        scene = scenes.get(scene_id)
        if scene is None:
            try:
                scene = scenes[scene_id] = _imported_scene(root, scene_id)
            except PredictionError as error:
                raise PredictionError(f"row {i}: {error}") from None
        try:
            validate_boxes(scene, meta, (box,))
        except PredictionError as error:
            message = str(error).removeprefix("row 0: ")
            raise PredictionError(f"row {i}: {message}") from None


def _now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# --- eval run | report | compare -------------------------------------------------------


def run_command(args: argparse.Namespace) -> None:
    _guarded(_run, args)


def _run(args: argparse.Namespace) -> None:
    root = _scenes_root(args)
    predictions = _existing_predictions_root(args)
    config_path = args.config
    protocol = args.protocol if isinstance(args.protocol, str) else None
    preset = args.preset if isinstance(args.preset, str) else None
    strict = bool(args.strict_requirements)
    if strict and preset is None:
        raise PredictionError(
            f"{STRICT_FLAG} needs --preset: it makes a contradicted requirement of an "
            "evaluation preset an error, and no preset was named. Add --preset <id> "
            f"(`coperceive eval presets list` prints the ids) or drop {STRICT_FLAG}."
        )
    # A model run can record the evaluation protocol it was made for: score_run uses it
    # only when neither --protocol, the config file nor --preset chose one (an explicit
    # choice wins).
    try:
        scoring = score_run(
            root,
            predictions,
            args.run_id,
            config_path=Path(config_path) if isinstance(config_path, str) else None,
            protocol=protocol,
            scene_ids=_split(args.scenes),
            created_utc=_now_utc(),
            command="eval run",
            preset=preset,
            strict_requirements=strict,
        )
    except EVAL_USER_ERRORS as exc:
        if isinstance(exc, RequirementError):
            # Strict mode stops the scoring, not the report: every result is printed (the
            # matching and the unreported ones too), then the error says nothing was scored.
            _print_requirements(exc.preset, exc.results)
        print(str(exc), file=sys.stderr)
        print_kept(predictions, str(args.run_id))
        raise SystemExit(1) from None
    print_scoring(scoring.report)
    print_preset(scoring, str(args.run_id))
    if scoring.report.errors:
        print_kept(predictions, str(args.run_id))
        raise SystemExit(1)


def presets_list_command(args: argparse.Namespace) -> None:
    _guarded(_presets_list, args)


def _presets_list(args: argparse.Namespace) -> None:
    presets = load_presets()
    if not args.json:
        print(render_list(presets), end="")
        return
    document = {
        "format": LIST_FORMAT,
        "format_version": LIST_VERSION,
        "presets": [
            preset_document(preset, config_sha256=config_sha256(preset.config))
            for preset in presets
        ],
    }
    print(json.dumps(document, indent=2, allow_nan=False))


def presets_show_command(args: argparse.Namespace) -> None:
    _guarded(_presets_show, args)


def _presets_show(args: argparse.Namespace) -> None:
    preset = get_preset(str(args.preset_id))
    digest = config_sha256(preset.config)
    if args.json:
        print(json.dumps(preset_document(preset, config_sha256=digest), indent=2, allow_nan=False))
    else:
        print(render_show(preset, config_sha256=digest), end="")


def print_scoring(report: RunReport) -> None:
    """The lines ``eval run`` prints (``model run --evaluate`` prints the same)."""
    print(
        f"evaluated {len(report.evaluated)} skipped {len(report.skipped)} "
        f"errors {len(report.errors)}"
    )
    for error in report.errors:
        print(f"error\t{error}")
    print("".join(f"warning\t{warning}\n" for warning in report.warnings), end="")


def print_kept(predictions: Path, run_id: str) -> None:
    """After a scoring that failed: that the results of an earlier one were kept, and what to do
    next. Nothing when there were none (``model run --evaluate`` prints the same)."""
    kept, failure = good_record(predictions, run_id), read_failure(predictions, run_id)
    if kept is None or failure is None:
        return
    preset = kept.get("preset")
    rules = cast(dict[str, object], preset).get("id") if isinstance(preset, dict) else None
    earlier = f"run {run_id!r} ({kept.get('created_utc')}, {rules or kept.get('protocol')})"
    errors, evaluated = (cast(list[object], failure.get(key)) for key in ("errors", "evaluated"))
    if errors:
        text = (
            f"{len(errors)} of {len(errors) + len(evaluated)} scenes could not be scored, so the "
            f"earlier scoring of {earlier} was kept and nothing was replaced. Repair the scenes "
            "named above, or leave them out with `coperceive eval run --scenes`, and score again."
        )
    else:
        text = (
            f"The earlier scoring of {earlier} is unchanged: this attempt replaced nothing. The "
            f"reason is in {predictions / run_id / FAILURE_FILE}. Correct the command and score "
            "again."
        )
    print(text, file=sys.stderr)


def print_preset(scoring: Scoring, run_id: str) -> None:
    """The lines about the evaluation preset a run was scored under: its id and hash, one
    line per requirement it declares with the result of comparing it with ``run.json``, and
    a ``warning:`` when the run contradicts one. Nothing without a preset."""
    if scoring.preset is None:
        return
    _print_requirements(scoring.preset, scoring.requirements)
    warning = contradiction_warning(scoring.preset.id, run_id, scoring.requirements)
    if warning is not None:
        print(warning)


def _print_requirements(preset: EvalPreset, results: Sequence[RequirementResult]) -> None:
    print(reference_line(preset.reference))
    for line in requirement_lines(results):
        print(line)


def contribution_plan_command(args: argparse.Namespace) -> None:
    _guarded(_contribution_plan, args)


def _contribution_plan(args: argparse.Namespace) -> None:
    plan = agent_contribution.plan_runs(
        _scenes_root(args),
        _existing_predictions_root(args),
        str(args.run_id),
        manifest_file=Path(args.manifest) if args.manifest else None,
        eval_config=Path(args.eval_config) if args.eval_config else None,
        checkpoint=Path(args.checkpoint) if args.checkpoint else None,
    )
    print(agent_contribution.render_plan(plan), end="")


def contribution_report_command(args: argparse.Namespace) -> None:
    _guarded(_contribution_report, args)


def _contribution_report(args: argparse.Namespace) -> None:
    predictions, clean_run = _existing_predictions_root(args), str(args.run_id)
    runs = [str(run) for run in cast(list[object], args.runs)]
    root = _scenes_root(args)
    document = agent_contribution.contribution_report(
        root,
        predictions,
        clean_run,
        runs,
        manifest_file=Path(args.manifest) if args.manifest else None,
        moved_m=float(args.moved_m),
    )
    for note in agent_contribution.unrecorded_agents(predictions, [clean_run, *runs]):
        print(f"note (not in run.json): {note}", file=sys.stderr)
    clean = recorded_preparations(root, predictions, clean_run)
    for run in runs:
        prepared = recorded_preparations(root, predictions, run)
        for warning in scene_warnings(clean_run, clean, run, prepared):
            print(warning["message"], file=sys.stderr)
    if args.csv:
        Path(args.csv).write_text(agent_contribution.csv_text(document), encoding="utf-8")
        print(f"wrote {args.csv}", file=sys.stderr)
    text = agent_contribution.document_text(document)
    if args.json == "-":
        print(text, end="")
        return
    if args.json:
        Path(args.json).write_text(text, encoding="utf-8")
        print(f"wrote {args.json}", file=sys.stderr)
    print(agent_contribution.render_summary(document), end="")


def budget_command(args: argparse.Namespace) -> None:
    _guarded(_budget, args)


def _budget(args: argparse.Namespace) -> None:
    from coperceive.evaluation.budget import build_budget
    from coperceive.evaluation.budget_report import markdown_text, write_report

    payloads: dict[str, str] = {}
    for item in cast(list[str], args.payload):
        run_id, equals, kind = item.rpartition("=")
        if not equals or not run_id:
            raise PredictionError(f"--payload {item!r} is not of the form RUN=KIND")
        if run_id in payloads:
            raise PredictionError(f"--payload names run {run_id!r} twice; name it once")
        payloads[run_id] = kind
    document = build_budget(
        _scenes_root(args),
        _existing_predictions_root(args),
        [str(run_id) for run_id in cast(list[object], args.runs)],
        payloads=payloads,
        threshold=cast(float | None, args.threshold),
    )
    print(markdown_text(document), end="")
    if args.out:
        written, no_plot = write_report(document, Path(str(args.out)))
        for path in written:
            print(f"wrote {path}", file=sys.stderr)
        if no_plot is not None:
            print(no_plot, file=sys.stderr)


def report_command(args: argparse.Namespace) -> None:
    _guarded(_report, args)


def _report(args: argparse.Namespace) -> None:
    root = _scenes_root(args)
    predictions = _existing_predictions_root(args)
    rows = _evaluated_rows(root, predictions, args.run_id)
    note = partial_note(predictions, rows)
    if note:
        print(note)
    unscored = _unscored_note(predictions, str(args.run_id))
    if unscored:
        print(unscored)
    print(render_report(rows, _thresholds(rows)), end="")


def _unscored_note(predictions: Path, run_id: str) -> str | None:
    """Names the scenes the run's last scoring failed on: nothing was written for them, so
    the files of an earlier scoring, when there are any, are still read. When the last scoring
    replaced nothing at all, a note says so first."""
    record, failure = read_record(predictions, run_id) or {}, read_failure(predictions, run_id)
    notes: list[str] = []
    if failure is not None:
        scenes, reason = _failed_scenes(failure), " ".join(str(failure.get("error")).split())
        what = f"reported an error for {scenes}" if scenes else f"failed ({reason})"
        notes.append(
            f"note: the last scoring of {run_id} {what}. It replaced nothing: the numbers below "
            f"are those of the scoring of {record.get('created_utc')}"
        )
    scenes = _failed_scenes(record)
    if scenes:
        which = "last" if failure is None else "earlier"
        notes.append(
            f"note: the {which} scoring of {run_id} reported an error for {scenes}. Such a scene "
            "is missing below or shows an earlier result; run `coperceive eval run` again to see "
            "why"
        )
    return "\n".join(notes) or None


def _failed_scenes(record: Mapping[str, object]) -> str:
    errors = record.get("errors")
    entries = cast(list[object], errors) if isinstance(errors, list) else []
    return ", ".join(str(entry).split(": ", 1)[0] for entry in entries)


def compare_command(args: argparse.Namespace) -> None:
    _guarded(_compare, args)


def _compare(args: argparse.Namespace) -> None:
    run_ids = [str(run_id) for run_id in cast(list[object], args.runs)]
    if len(run_ids) < 2 or len(run_ids) > 4:
        raise PredictionError("eval compare takes 2, 3 or 4 runs")
    boxes = cast(list[str], args.box_comparison) if args.box_comparison else None
    if boxes is not None and len(run_ids) != 2:
        raise PredictionError(
            "--box-comparison compares exactly two runs; name two runs or drop the flag"
        )
    if (
        boxes is not None
        and isinstance(args.json, str)
        and Path(boxes[1]).resolve() == Path(args.json).resolve()
    ):
        raise PredictionError(
            "--box-comparison PATH and --json name the same file, so one document would "
            "replace the other; give two different paths"
        )
    root = _scenes_root(args)
    predictions = _existing_predictions_root(args)
    loaded = [(run_id, _evaluated_rows(root, predictions, run_id)) for run_id in run_ids]
    for run_id, rows in loaded:
        note = partial_note(predictions, rows)
        if note:
            print(f"{run_id}: {note}")
        unscored = _unscored_note(predictions, run_id)
        if unscored:
            print(unscored)
    thresholds = _thresholds(loaded[0][1])
    for run_id, rows in loaded[1:]:
        other = _thresholds(rows)
        if other != thresholds:
            raise PredictionError(
                f"run {run_id!r} thresholds {list(other)} differ from "
                f"{loaded[0][0]!r} {list(thresholds)}"
            )
    first_id, first_rows = loaded[0]
    for run_id, rows in loaded[1:]:
        # AP under another protocol is another quantity: refuse. The label names the
        # ranking scope, the ground truth, its range under connected_union, and legacy.
        if protocol_label(rows) != protocol_label(first_rows):
            raise PredictionError(
                f"runs {first_id!r} and {run_id!r} were evaluated under different protocols "
                f"({protocol_label(first_rows)} vs {protocol_label(rows)}), so their numbers "
                "cannot be compared; run `coperceive eval run` again with one config"
            )
    # Built before anything is printed, so a scene it cannot compare stops the command
    # here; written last, so stdout and compare.json are the same with and without it.
    box_document = (
        build_box_comparison(
            predictions,
            boxes[0],
            run_ids[0],
            run_ids[1],
            distance_edges=_distance_edges(args),
            visibility_edges=_visibility_edges(args),
        )
        if boxes is not None
        else None
    )
    warnings: list[dict[str, object]] = []
    for run_id, rows in loaded[1:]:
        difference = config_note(loaded[0][0], loaded[0][1], run_id, rows)
        if difference:
            print(difference)
        # Beside the refusals above and the note, never instead of them: two runs scored
        # under another evaluation preset (id or hash), or only one of them under a preset.
        warning = preset_warning(loaded[0][0], loaded[0][1], run_id, rows)
        if warning is not None:
            warnings.append(warning)
            print(warning["message"])
    # Two runs of one scene are comparable only while it is the same scene.
    prepared = {name: recorded_preparations(root, predictions, name) for name in run_ids}
    for run_id in run_ids[1:]:
        for warning in scene_warnings(first_id, prepared[first_id], run_id, prepared[run_id]):
            warnings.append(warning)
            print(warning["message"])
    if len(loaded) == 2:
        print(render_compare(loaded[0][1], loaded[1][1], thresholds), end="")
    else:
        print(render_multi(loaded, thresholds), end="")
    by = _breakdown_names(args.by)
    if args.json or args.by:
        names = by if args.by else BREAKDOWNS
        document = _compare_document(args, root, predictions, loaded, thresholds, names, warnings)
        if args.by:
            print()
            print(render_breakdowns(document, criterion_of(loaded[0][1])), end="")
        if isinstance(args.json, str):
            destination = Path(args.json)
            write_compare(destination, document)
            print(f"wrote {destination}", file=sys.stderr)
    if boxes is not None and box_document is not None:
        box_destination = Path(boxes[1])
        write_box_comparison(box_destination, box_document)
        print(f"wrote {box_destination}", file=sys.stderr)


def failures_command(args: argparse.Namespace) -> None:
    _guarded(_failures, args)


@dataclass(frozen=True)
class FailuresRequest:
    """One ``eval failures`` request, from the command line or from the app's route.

    The fields are the command's flags. ``group_by`` is None without ``--group-by``: with
    no groups and no list the document is version 1. ``bins`` holds the text of each
    ``--<word>-bins`` flag by its word (``distance``, ``visibility``, ``pose``, ``timing``).
    """

    run_id: str
    top: int = 50
    weights: FailureWeights = field(default_factory=FailureWeights)
    latency_run: str | None = None
    from_scores: bool = False
    group_by: str | None = None
    named_list: str | None = None
    against: str | None = None
    bins: Mapping[str, str | None] = field(default_factory=lambda: dict[str, str | None]())


def failure_weights(text: str, name: str) -> FailureWeights:
    """The weights of a ``--weights`` file's text; ``name`` says where it came from."""
    try:
        loaded: object = json.loads(text)
    except ValueError as error:
        raise PredictionError(f"{name}: {error}") from error
    if not isinstance(loaded, dict):
        raise PredictionError(f"{name} must be a JSON object")
    return weights_from_json(cast(dict[str, object], loaded))


def failures_document(
    root: Path,
    predictions: Path,
    request: FailuresRequest,
    *,
    say: Callable[[str], None],
    measure: Callable[[Path], Measures] | None = None,
) -> dict[str, object]:
    """The ``failures.json`` of one request, as ``coperceive eval failures --json`` prints it.

    ``say`` receives every ``note:`` and ``warning:`` line, which the command prints on
    standard error. ``measure`` gives the scene-table measures of one scene directory in
    place of reading them (the app's route keeps them per scene).
    """
    if isinstance(request.top, bool) or request.top < 1:
        raise PredictionError("--top must be at least 1")
    run_id = request.run_id
    rows = _evaluated_rows(root, predictions, run_id)
    weights = request.weights
    by = tuple(_split(request.group_by) or ())
    named = request.named_list
    reference = request.against
    extended = request.group_by is not None or named is not None or reference is not None
    if extended:
        # Every refusal that needs no record comes before the records are read.
        check_request(by, named, against=reference is not None)
        if reference is not None:
            _check_comparable(root, predictions, run_id, rows, reference, say)
    edges = _group_edges(request.bins, by)
    records, origin = load_run_records(root, predictions, run_id, from_scores=request.from_scores)
    latency: tuple[OutcomeRecord, ...] | None = None
    if isinstance(request.latency_run, str):
        if not _declares_latency(predictions, request.latency_run):
            raise PredictionError(
                f"run {request.latency_run!r} has no latency perturbation (latency_frames or "
                "latency_ms, or a time_offset_ms of an agent, in perturbation.json or "
                "provenance); name a run whose fault spec delays other agents"
            )
        _evaluated_rows(root, predictions, request.latency_run)
        latency, _latency_origin = load_run_records(
            root, predictions, request.latency_run, from_scores=request.from_scores
        )
    if not extended:
        return mine_failures(
            records, run_id=run_id, weights=weights, top=request.top, latency_records=latency
        )
    return _failure_groups(
        request, root, predictions, rows, (records, origin), latency, by, edges, say, measure
    )


def _failures(args: argparse.Namespace) -> None:
    if not isinstance(args.top, int) or isinstance(args.top, bool) or args.top < 1:
        raise PredictionError("--top must be at least 1")
    root = _scenes_root(args)
    predictions = _existing_predictions_root(args)
    weights = FailureWeights()
    if isinstance(args.weights, str):
        try:
            text = Path(args.weights).read_text(encoding="utf-8")
        except OSError as error:
            raise PredictionError(f"--weights: {error}") from error
        weights = failure_weights(text, "--weights")
    request = FailuresRequest(
        run_id=str(args.run_id),
        top=args.top,
        weights=weights,
        latency_run=_text(args.latency_run),
        from_scores=bool(args.from_scores),
        group_by=_text(args.group_by),
        named_list=_text(args.list),
        against=_text(args.against),
        bins={flag: _text(getattr(args, f"{flag}_bins")) for flag, *_rest in _FAILURE_BINS},
    )
    document = failures_document(root, predictions, request, say=_stderr)
    if args.json == "-":
        print(json.dumps(document, indent=2, allow_nan=False))
        return
    if "list" not in document:
        print(render_failures(document), end="")
    print(render_extras(document), end="")
    if isinstance(args.json, str):
        destination = Path(args.json)
        write_failures(destination, document)
        print(f"wrote {destination}", file=sys.stderr)


def _check_comparable(
    root: Path,
    predictions: Path,
    run_id: str,
    rows: Sequence[Row],
    reference: str,
    say: Callable[[str], None],
) -> None:
    """The refusals of `eval compare`: badness under other rules is another quantity.

    Runs it does not refuse get a note for another config and the preset warning of
    `eval compare` (another id or hash, a preset on one run only, or a run whose scenes do
    not all record the same one), and its warnings for scenes that were prepared again.
    """
    other = _evaluated_rows(root, predictions, reference)
    if _thresholds(other) != _thresholds(rows):
        raise PredictionError(
            f"run {reference!r} thresholds {list(_thresholds(other))} differ from "
            f"{run_id!r} {list(_thresholds(rows))}; run `coperceive eval run` again with "
            "one config"
        )
    if protocol_label(other) != protocol_label(rows):
        raise PredictionError(
            f"runs {run_id!r} and {reference!r} were evaluated under different "
            f"protocols ({protocol_label(rows)} vs {protocol_label(other)}), so their "
            "numbers cannot be compared; run `coperceive eval run` again with one config"
        )
    difference = config_note(run_id, rows, reference, other)
    if difference:
        say(difference)
    # The warning of `eval compare`, from the same function: one rule and one wording.
    warning = preset_warning(run_id, rows, reference, other)
    if warning is not None:
        say(str(warning["message"]))
    here = recorded_preparations(root, predictions, run_id)
    there = recorded_preparations(root, predictions, reference)
    for warning in scene_warnings(run_id, here, reference, there):
        say(str(warning["message"]))


def _failure_groups(
    request: FailuresRequest,
    root: Path,
    predictions: Path,
    rows: Sequence[Row],
    loaded: tuple[Sequence[OutcomeRecord], str],
    latency: Sequence[OutcomeRecord] | None,
    by: tuple[str, ...],
    edges: GroupEdges,
    say: Callable[[str], None],
    measure: Callable[[Path], Measures] | None,
) -> dict[str, object]:
    """Version 2 of ``failures.json``: ``--group-by``, ``--list`` and ``--against``."""
    records, origin = loaded
    run_id = request.run_id
    scene_causes = any(cause in SCENE_CAUSES for cause in by)
    against: tuple[str, tuple[OutcomeRecord, ...]] | None = None
    if isinstance(request.against, str):
        # A run read from its match table alone has no distances: a box both runs miss
        # would weigh differently on the two sides and show up as a difference.
        _refuse_without_distances(run_id, origin)
        other, other_origin = load_run_records(
            root, predictions, request.against, from_scores=request.from_scores
        )
        _refuse_without_distances(request.against, other_origin)
        against = (request.against, other)
    elif origin == "unavailable":
        say(
            f"note: run {run_id!r} has no stored outcomes.json for every evaluated scene, so "
            "with --from-scores some distances are unknown: those failures are in the distance "
            "bucket unknown, their agents bucket is 1, 2+ or unknown, and their badness uses "
            f"the unknown-distance weight; run `coperceive eval run {run_id}` again or drop "
            "--from-scores"
        )
    document = mine_failure_groups(
        records,
        run_id=run_id,
        weights=request.weights,
        top=request.top,
        latency_records=latency,
        group_by=by,
        measures=(
            load_measures(root, predictions, run_id, measure=measure) if scene_causes else None
        ),
        edges=edges,
        named_list=request.named_list,
        against=against,
        run_perturbation=_perturbation(predictions, run_id) if scene_causes else None,
        distance_source=origin,
    )
    # A stale outcomes.json (--from-scores after a new `eval run` failed half way) would
    # make the groups disagree with the report: say so instead of printing both silently.
    totals = cast(dict[str, object], document["totals"])
    counted = (totals["misses"], totals["false_positives"])
    scored = tuple(sum(_count(row.values.get(key)) for row in rows) for key in ("miss", "fp"))
    if counted != scored:
        say(
            f"warning: run {run_id!r} counts {counted[0]} misses and {counted[1]} false "
            f"positives here but {scored[0]} and {scored[1]} in metrics.json; run "
            f"`coperceive eval run {run_id}` again so both read one evaluation"
        )
    return document


def _group_edges(bins: Mapping[str, str | None], by: Sequence[str]) -> GroupEdges:
    """The bucket edges the ``--<word>-bins`` flags ask for; each needs its cause grouped."""
    edges = GroupEdges()
    for flag, cause, name, _help in _FAILURE_BINS:
        value = bins.get(flag)
        if value is None:
            continue
        if cause not in by:
            raise PredictionError(f"--{flag}-bins needs --group-by {cause}")
        upper = 1.0 if flag == "visibility" else None
        default = cast(tuple[float, ...], getattr(edges, name))
        chosen = _edges(value, default, f"{flag}-bins", upper=upper)
        if upper is None and chosen[0] != 0.0:
            # Below the first edge a value would be in the bucket unknown, which means "none".
            raise PredictionError(f"--{flag}-bins must start at 0, so every value has a bucket")
        edges = replace(edges, **{name: chosen})
    return edges


def _stderr(line: str) -> None:
    print(line, file=sys.stderr)


def _text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _refuse_without_distances(run_id: str, origin: str) -> None:
    if origin == "unavailable":
        raise PredictionError(
            f"run {run_id!r} has no stored outcomes.json for every evaluated scene, so with "
            "--from-scores its distances are unknown and its badness cannot be compared with "
            f"another run's; run `coperceive eval run {run_id}` again or drop --from-scores"
        )


def _count(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _perturbation(predictions: Path, run_id: str) -> dict[str, object] | None:
    """The perturbation the run recorded: run.json provenance, else its perturbation.json."""
    raw: object = (read_run_meta(predictions, run_id).provenance or {}).get("perturbation")
    path = predictions / run_id / "perturbation.json"
    if not isinstance(raw, dict) and path.is_file():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise PredictionError(f"{path}: {error}") from error
    return cast(dict[str, object], raw) if isinstance(raw, dict) else None


def _declares_latency(predictions: Path, run_id: str) -> bool:
    path = predictions / run_id / "perturbation.json"
    if path.is_file():
        try:
            loaded: object = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise PredictionError(f"{path}: {error}") from error
        if isinstance(loaded, dict) and declares_latency(cast(dict[str, object], loaded)):
            return True
    provenance = read_run_meta(predictions, run_id).provenance or {}
    raw = provenance.get("perturbation")
    return isinstance(raw, dict) and declares_latency(cast(dict[str, object], raw))


def _breakdown_names(value: object) -> tuple[str, ...]:
    if not isinstance(value, str) or not value.strip():
        return BREAKDOWNS
    names = tuple(item.strip() for item in value.split(",") if item.strip())
    unknown = [name for name in names if name not in BREAKDOWNS]
    if unknown:
        raise PredictionError(
            f"unknown breakdown {unknown[0]!r}; choose from {', '.join(BREAKDOWNS)}"
        )
    if not names:
        raise PredictionError(f"--by expects one of {', '.join(BREAKDOWNS)}")
    return names


def _edges(
    value: object, default: tuple[float, ...], name: str, *, upper: float | None
) -> tuple[float, ...]:
    if not isinstance(value, str) or not value.strip():
        return default
    try:
        edges = tuple(float(item) for item in value.split(",") if item.strip())
    except ValueError as error:
        raise PredictionError(f"--{name} must be comma-separated numbers") from error
    if not edges:
        raise PredictionError(f"--{name} needs at least one number")
    if any(edge != edge or edge in (float("inf"), float("-inf")) for edge in edges):
        raise PredictionError(f"--{name} must be finite")
    if upper is not None and any(edge <= 0.0 or edge >= upper for edge in edges):
        raise PredictionError(f"--{name} values must be between 0 and {upper}")
    if upper is None and any(edge < 0.0 for edge in edges):
        raise PredictionError(f"--{name} must be zero or positive")
    if any(right <= left for left, right in zip(edges, edges[1:], strict=False)):
        raise PredictionError(f"--{name} must be strictly increasing")
    return edges


def _distance_edges(args: argparse.Namespace) -> tuple[float, ...]:
    return _edges(args.distance_bins, DEFAULT_DISTANCE_EDGES, "distance-bins", upper=None)


def _visibility_edges(args: argparse.Namespace) -> tuple[float, ...]:
    return _edges(args.visibility_bins, DEFAULT_VISIBILITY_EDGES, "visibility-bins", upper=1.0)


def _compare_document(
    args: argparse.Namespace,
    root: Path,
    predictions: Path,
    loaded: Sequence[tuple[str, tuple[Row, ...]]],
    thresholds: Sequence[float],
    breakdowns: Sequence[str],
    warnings: Sequence[dict[str, object]],
) -> dict[str, object]:
    distance_edges = _distance_edges(args)
    visibility_edges = _visibility_edges(args)
    runs: list[tuple[str, tuple[OutcomeRecord, ...]]] = []
    origins: list[str] = []
    for run_id, _rows in loaded:
        records, origin = load_run_records(
            root, predictions, run_id, from_scores=bool(args.from_scores)
        )
        runs.append((run_id, records))
        origins.append(origin)
    if all(origin == "scene" for origin in origins):
        distance_source = "scene"
    elif all(origin == "outcomes" for origin in origins):
        distance_source = "outcomes"
    else:
        distance_source = "unavailable"
    return build_compare(
        runs,
        thresholds=thresholds,
        breakdowns=breakdowns,
        distance_edges=distance_edges,
        visibility_edges=visibility_edges,
        distance_source=distance_source,
        ranking_scope=protocol_of(loaded[0][1])[0],
        protocol=protocol_block(loaded[0][1]),
        run_presets=run_presets_json(loaded),
        warnings=warnings,
    )


def _evaluated_rows(root: Path, predictions: Path, run_id: str) -> tuple[Row, ...]:
    read_run_meta(predictions, run_id)
    rows = collect(root, predictions, run_id)
    if not rows:
        raise PredictionError(
            f"run {run_id!r} has no evaluated scene under {root} "
            f"(no metrics.json next to a {BOXES_FILE}); run `coperceive eval run {run_id}` first"
        )
    return rows


def _thresholds(rows: Sequence[Row]) -> tuple[float, ...]:
    value = rows[0].values.get("thresholds")
    if not isinstance(value, tuple):
        return ()
    return tuple(float(cast(float, t)) for t in cast(tuple[object, ...], value))
