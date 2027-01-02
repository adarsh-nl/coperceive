# SPDX-License-Identifier: Apache-2.0
"""Accuracy against bytes per frame over evaluated runs (``docs/spec/communication-budget.md``).

:func:`build_budget` reads two or more runs that were scored on the same frames and sets each
run's accuracy beside the bytes the other agents sent the receiver. No size is worked out here:
features come from the run's ``transmitted.json``, boxes and raw points from
:mod:`coperceive.payload_sizes`. A run whose payload cannot be measured keeps its accuracy and
has no size, with the reason. :mod:`coperceive.evaluation.budget_report` writes the files.
"""

from __future__ import annotations

import json
import shlex
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from coperceive.errors import CoperceiveError
from coperceive.evaluation.config import threshold_key
from coperceive.evaluation.evaluate import (
    KIND_GT,
    METRICS_FILE,
    SOURCE_FUSED,
    SOURCE_SINGLE,
    read_matches,
    read_metrics,
    scene_output_dir,
    world_box,
)
from coperceive.evaluation.matching import IGNORED
from coperceive.evaluation.predictions import PredictionBox, RunMeta, read_boxes, read_run_meta
from coperceive.evaluation.report import (
    PRESET_WARNING,
    SCENE_WARNING,
    Row,
    aggregate,
    ap_column,
    collect,
    config_note,
    partial_note,
    preset_warning,
    protocol_block,
    protocol_label,
    recorded_preparations,
    recorded_presets,
    scene_warnings,
)
from coperceive.model import Annotation, Scene
from coperceive.models.transmitted import TransmittedError, read_listed_sizes
from coperceive.payload_sizes import PayloadError, measure_payloads
from coperceive.store import read_scene
from coperceive.viewdata import scene_directories

FORMAT = "coperceive-communication-budget"
FORMAT_VERSION = 1
MAX_RUNS = 32
FEATURES, BOXES, RAW_POINTS, NONE = KINDS = ("features", "boxes", "raw_points", "none")
KIND_LABELS = {FEATURES: "features", BOXES: "boxes", RAW_POINTS: "raw points", NONE: "nothing"}
WIDTH_OPTION = "transmit_bits"  # the one option in which the runs of a line differ

_KIND_HELP = (
    "features (intermediate fusion), boxes (late fusion), raw_points (early fusion) or none "
    "(a single agent)"
)
_IDENTITY_KEYS = (  # docs/spec/communication-budget.md, "Lines", also lists what is not compared
    *("plugin", "plugin_version", "model", "manifest_sha256", "loaded_model", "code_commit"),
    *("git_commit", "agents", "perturbation", "repair", "eval_noise", "plugin_python"),
    "dependencies",
)
_GEOMETRY = ("cx", "cy", "cz", "length", "width", "height", "qw", "qx", "qy", "qz")
_MATCHED = ("kind", "agent_id", "source", "time_us", "category", "row", "score", "status")

FrameKey = tuple[str, str, int]  # one scored frame: scene, receiver, sample time


class BudgetError(CoperceiveError):
    """The runs cannot be set side by side. The message says why and what to do."""


@dataclass(frozen=True)
class _Run:
    """One evaluated run and the output of it that is scored here."""

    run_id: str
    meta: RunMeta
    kind: str
    declared_by: str  # "run.json" or "option"
    source: str
    rows: tuple[Row, ...]
    frames: tuple[FrameKey, ...]
    # Ground-truth row -> what the evaluation config decides about it (class, ignored).
    ground_truth: Mapping[tuple[object, ...], tuple[object, bool]]
    faulted: bool
    input_noise: str | None  # what the plugin added to its own inputs; None with a fault spec
    provenance: Mapping[str, object]
    agents: list[str] | None  # those of ``model run --agents``; None when not recorded


@dataclass(frozen=True)
class _Sent:
    """What was sent in each scored frame, or the reason why that is not known."""

    totals: tuple[int, ...] = ()
    senders: tuple[str, ...] = ()
    alone: int = 0  # frames with no sender
    reason: str | None = None
    bits: int | None = None
    layers: tuple[str, ...] | None = None


def build_budget(
    scenes_root: Path,
    predictions_root: Path,
    run_ids: Sequence[str],
    *,
    payloads: Mapping[str, str] | None = None,
    threshold: float | None = None,
) -> dict[str, object]:
    """The document. It does not depend on the order of ``run_ids``.

    ``payloads`` says what the agents of a run sent where its ``run.json`` does not;
    ``threshold`` is the one the plot shows (default: the display threshold of the evaluation).
    """
    declared = dict(payloads or {})
    _check_request(run_ids, declared)
    order = sorted(run_ids)
    evaluated = {run_id: _evaluated(scenes_root, predictions_root, run_id) for run_id in order}
    metas = {run_id: read_run_meta(predictions_root, run_id) for run_id in order}
    first, rows = order[0], evaluated[order[0]]
    partial = {run_id: partial_note(predictions_root, evaluated[run_id]) for run_id in order}
    notes = [f"{run_id}: {text}" for run_id, text in partial.items() if text is not None]
    warnings: list[dict[str, object]] = []
    prepared = {name: recorded_preparations(scenes_root, predictions_root, name) for name in order}
    same_config = True
    for run_id in order[1:]:
        _check_rules(metas[first], rows, metas[run_id], evaluated[run_id])
        note = config_note(first, rows, run_id, evaluated[run_id])
        if note is not None:
            same_config = False
            notes.append(note)
        warning = preset_warning(first, rows, run_id, evaluated[run_id])
        if warning is not None:
            warnings.append(warning)
        warnings += scene_warnings(first, prepared[first], run_id, prepared[run_id])
    scenes = _SceneTables(scenes_root)
    runs = [
        _load(predictions_root, scenes, metas[run_id], evaluated[run_id], declared.get(run_id))
        for run_id in order
    ]
    for run in runs[1:]:
        _check_receivers(runs[0], run)
        _check_ground_truth(runs[0], run)
    thresholds = _thresholds(rows)
    sent = [_sent(run, predictions_root, scenes) for run in runs]
    for run, item in zip(runs, sent, strict=True):
        if run.kind in (BOXES, RAW_POINTS) and item.reason is None:
            who = "of the scene" if run.agents is None else "that its run.json lists"
            notes.append(
                f"note: the {KIND_LABELS[run.kind]} of run {run.run_id!r} are counted for every "
                f"other agent {who} with a pose at the frame; run.json does not say whether the "
                "model left one out, for its distance for example"
            )
        if run.input_noise is not None:
            notes.append(
                f"note: the plugin of run {run.run_id!r} added noise to its own inputs (eval_noise "
                f"{run.input_noise!r} in run.json), so its accuracy is not that of clean inputs"
            )
    lines, line_notes = _lines(runs, sent)
    document: dict[str, object] = {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "evaluation": {
            "protocol": protocol_block(rows),
            "thresholds": list(thresholds),
            "plot_threshold": _plot_threshold(rows, thresholds, threshold),
            "same_config": same_config,
        },
        "frames": len(runs[0].frames),
        "scenes": [
            _scene_json(scene_id, runs[0].frames)
            for scene_id in sorted({key[0] for key in runs[0].frames})
        ],
        "runs": [
            _run_json(run, item, evaluated[run.run_id], thresholds)
            for run, item in zip(runs, sent, strict=True)
        ],
        "lines": lines,
        "notes": [*notes, *line_notes],
        "warnings": warnings,
    }
    document["caption"] = _caption(document)
    return document


def check_request(
    predictions_root: Path, run_ids: Sequence[str], payloads: Mapping[str, str]
) -> None:
    """Refuse what the request and each ``run.json`` alone decide, before any scene is read:
    how many runs, a run named twice, and a payload that is unknown, not said or contradicted.
    :func:`build_budget` checks the same again; a caller that has to fetch scenes asks first."""
    _check_request(run_ids, payloads)
    for run_id in sorted(run_ids):
        provenance = read_run_meta(predictions_root, run_id).provenance or {}
        _payload_kind(run_id, provenance, _listed_agents(provenance), payloads.get(run_id))


def _check_request(run_ids: Sequence[str], declared: Mapping[str, str]) -> None:
    if len(set(run_ids)) != len(run_ids):
        raise BudgetError("a run is named twice; name each run once")
    if not 2 <= len(run_ids) <= MAX_RUNS:
        raise BudgetError(f"eval budget takes 2 to {MAX_RUNS} runs, not {len(run_ids)}")
    for run_id, kind in declared.items():
        if run_id not in run_ids:
            raise BudgetError(f"--payload names run {run_id!r}, which is not one of the runs")
        if kind not in KINDS:
            raise BudgetError(
                f"--payload {run_id}={kind}: the payload must be {_KIND_HELP}, not {kind!r}"
            )


def _evaluated(scenes_root: Path, predictions_root: Path, run_id: str) -> tuple[Row, ...]:
    read_run_meta(predictions_root, run_id)
    rows = collect(scenes_root, predictions_root, run_id)
    if not rows:
        raise BudgetError(
            f"run {run_id!r} has no evaluated scene under the scenes root; run "
            f"`coperceive eval run {shlex.quote(run_id)}` first"
        )
    return rows


def _check_rules(a: RunMeta, left: Sequence[Row], b: RunMeta, right: Sequence[Row]) -> None:
    """The two refusals of ``eval compare`` in its words, and two of this report: the matching
    criterion, which the protocol label does not name, and the box classes."""
    first, run_id = a.run_id, b.run_id
    if _thresholds(left) != _thresholds(right):
        raise BudgetError(
            f"run {run_id!r} thresholds {list(_thresholds(right))} differ from "
            f"{first!r} {list(_thresholds(left))}; run `coperceive eval run` again with one config"
        )
    if protocol_label(left) != protocol_label(right):
        raise BudgetError(
            f"runs {first!r} and {run_id!r} were evaluated under different protocols "
            f"({protocol_label(left)} vs {protocol_label(right)}), so their numbers "
            "cannot be compared; run `coperceive eval run` again with one config"
        )
    criteria = [str(protocol_block(rows)["criterion"]) for rows in (left, right)]
    if criteria[0] != criteria[1]:
        raise BudgetError(
            f"runs {first!r} and {run_id!r} were matched by different criteria "
            f"({' vs '.join(criteria)}), so their accuracy is not the same quantity; run "
            "`coperceive eval run` again with one config"
        )
    if set(a.categories) != set(b.categories):
        classes = [", ".join(sorted(meta.categories)) or "none" for meta in (a, b)]
        raise BudgetError(
            f"runs {first!r} and {run_id!r} have different box classes ({' vs '.join(classes)}), "
            "so their accuracy is not over the same classes; compare models with one class list"
        )


def _thresholds(rows: Sequence[Row]) -> tuple[float, ...]:
    return cast(tuple[float, ...], rows[0].values.get("thresholds", ()))


def _plot_threshold(rows: Sequence[Row], thresholds: Sequence[float], asked: float | None) -> float:
    if asked is not None:
        if asked not in thresholds:
            raise BudgetError(
                f"--threshold {asked:g} is not one the runs were evaluated at; choose one of "
                f"{', '.join(map(threshold_key, thresholds))}"
            )
        return float(asked)
    display = (rows[0].config or {}).get("display_threshold")
    return float(display) if isinstance(display, (int, float)) else thresholds[0]


def _listed_agents(provenance: Mapping[str, object]) -> list[str] | None:
    """The agents that ``run.json`` lists, or ``None`` when it does not say."""
    listed = provenance.get("agents")
    return list(map(str, cast(list[object], listed))) if isinstance(listed, list) else None


def _payload_kind(
    run_id: str, provenance: Mapping[str, object], agents: list[str] | None, option: str | None
) -> tuple[str, str]:
    """What the run's agents sent and who says so. A run id, a model name or a source note is
    never read for it: ``run.json`` has no field for the kind of fusion."""
    recorded = None
    if "transmitted_features" in provenance:
        recorded = FEATURES
    elif agents is not None and len(agents) == 1:
        recorded = NONE
    if recorded is not None:
        if option not in (None, recorded):
            why = "that one agent ran alone" if recorded == NONE else "transmitted features"
            raise BudgetError(
                f"--payload {run_id}={option} contradicts the run: its run.json records {why}, "
                f"which is payload {recorded}; leave the option out for this run"
            )
        return recorded, "run.json"
    if option is None:
        raise BudgetError(
            f"run.json of run {run_id!r} does not say what its agents sent; pass --payload "
            f"{shlex.quote(run_id)}=KIND, where KIND is {_KIND_HELP}"
        )
    if option == NONE and agents is not None:
        raise BudgetError(
            f"--payload {run_id}=none contradicts the run: its run.json lists {len(agents)} "
            "agents; name the payload they sent"
        )
    return option, "option"


def _load(
    root: Path, scenes: _SceneTables, meta: RunMeta, rows: Sequence[Row], option: str | None
) -> _Run:
    run_id, provenance = meta.run_id, meta.provenance or {}
    agents = _listed_agents(provenance)
    kind, declared_by = _payload_kind(run_id, provenance, agents, option)
    present = {row.source for row in rows}
    source = SOURCE_SINGLE if kind == NONE and SOURCE_SINGLE in present else SOURCE_FUSED
    if source not in present:
        raise BudgetError(
            f"run {run_id!r} has no evaluated {source} output (it has "
            f"{', '.join(sorted(present))}), so no result used what the agents sent; choose a run "
            f"of a cooperative model, or pass --payload {shlex.quote(run_id)}=none for a single "
            "agent's own result"
        )
    if kind == NONE and source == SOURCE_FUSED and declared_by == "option":
        raise BudgetError(
            f"--payload {run_id}=none: the result of the run is a fused output, and its run.json "
            "does not say that one agent ran alone; run the model again with --agents AGENT"
        )
    scored = tuple(row for row in rows if row.source == source)
    truth: dict[tuple[object, ...], tuple[object, bool]] = {}
    frames: list[FrameKey] = []
    names = ("agent_id", "time_us", "row", *_GEOMETRY)
    for scene_id in sorted({row.scene_id for row in rows}):
        directory = scene_output_dir(root, run_id, scene_id)
        stored = read_matches(directory, columns=(*_MATCHED, *_GEOMETRY))
        table = cast(list[dict[str, object]], stored.to_pylist())
        samples = _scored_frames(directory, scene_id, source)
        boxes = read_boxes(root, run_id, scene_id)
        _check_fresh(run_id, scenes, scene_id, samples, table, boxes)
        for item in table:
            if item["kind"] == KIND_GT and item["source"] == source:
                key = (scene_id, *(item[name] for name in names))
                truth[key] = (item["category"], item["status"] == IGNORED)
        frames += samples
    # The faults are in run.json, or in a file beside it that says which they are.
    faulted = isinstance(provenance.get("perturbation"), dict)
    faulted = faulted or (root / run_id / "perturbation.json").is_file()
    if not frames:
        raise BudgetError(f"run {run_id!r} has no scored frame; evaluate it on scenes with poses")
    noise = provenance.get("eval_noise")
    clean = faulted or not isinstance(noise, str) or noise in ("", "none")
    noisy = None if clean else str(noise)
    done = (tuple(sorted(frames)), truth, faulted, noisy, provenance, agents)
    return _Run(run_id, meta, kind, declared_by, source, scored, *done)


def _scored_frames(directory: Path, scene_id: str, source: str) -> list[FrameKey]:
    """Every sample ``metrics.json`` lists for the scored output."""
    found: list[FrameKey] = []
    for output in cast(list[dict[str, object]], read_metrics(directory).get("outputs", [])):
        if output.get("source") != source:
            continue
        for sample in cast(list[dict[str, object]], output.get("samples", [])):
            time_us = sample.get("time_us")
            if type(time_us) is not int:
                raise BudgetError(f"{directory / METRICS_FILE}: a sample has no time_us")
            found.append((scene_id, str(output.get("agent_id")), time_us))
    return found


def _scene_changed(run_id: str, scene_id: str, what: str) -> BudgetError:
    return BudgetError(
        f"scene {scene_id!r} is not the one that run {run_id!r} was evaluated on: it was prepared "
        f"again ({what}). If the run was made on the earlier scene, run the model again with "
        f"--force; then run `coperceive eval run {shlex.quote(run_id)}` again"
    )


def _check_fresh(
    run_id: str,
    scenes: _SceneTables,
    scene_id: str,
    samples: Sequence[FrameKey],
    table: Sequence[Mapping[str, object]],
    boxes: Sequence[PredictionBox],
) -> None:
    """The evaluation is one of the scene as it is now and of the boxes in ``boxes.parquet``.

    Every pose of a receiver is one sample, and every scored box is where the evaluation puts
    it and belongs to an agent with a pose there. The senders of boxes and raw points are read
    from this scene. File times are not used: a copied run folder has new ones.
    """
    scene, posed = scenes.scene(scene_id), scenes.posed(scene_id)
    receivers = {key[1] for key in samples}
    now = {(agent, time_us) for agent in receivers for time_us in posed.get(agent, ())}
    moved = {key[1:] for key in samples} ^ now
    if moved:
        agent, time_us = min(moved)
        what = "has a new pose" if (agent, time_us) in now else "has no pose"
        raise _scene_changed(run_id, scene_id, f"{agent} {what} at {time_us} us")
    annotations = dict(enumerate(scene.annotations))
    names = ("agent_id", "source", "time_us", "category", "score")
    scored: dict[object, tuple[object, ...]] = {}
    for item in table:
        is_truth, time_us = item["kind"] == KIND_GT, cast(int, item["time_us"])
        truth = annotations.get(cast(int, item["row"])) if is_truth else None
        agent = str(item["agent_id"]) if truth is None else truth.agent_id
        if time_us not in posed.get(agent, ()):
            raise _scene_changed(run_id, scene_id, f"{agent} has no pose at {time_us} us")
        if not is_truth:
            scored[item["row"]] = (*(item[name] for name in names), *_stored(item))
        elif truth is None or truth.time_us != time_us or _placed(scene, truth) != _stored(item):
            what = f"the ground truth of {item['agent_id']} at {time_us} us is not the same"
            raise _scene_changed(run_id, scene_id, what)
    if len(scored) != len(boxes) or not all(
        box.time_us in posed.get(box.agent_id, ())
        and scored.get(row) == (*(getattr(box, name) for name in names), *_placed(scene, box))
        for row, box in enumerate(boxes)
    ):
        raise BudgetError(
            f"the evaluation of run {run_id!r} is older than its boxes: in scene {scene_id!r} the "
            "scored predictions are not those of boxes.parquet; run "
            f"`coperceive eval run {shlex.quote(run_id)}` again"
        )


def _stored(item: Mapping[str, object]) -> tuple[object, ...]:
    return tuple(item[name] for name in _GEOMETRY)


def _placed(scene: Scene, box: PredictionBox | Annotation) -> tuple[object, ...]:
    """The box in the world frame by the evaluation's own function, as :func:`_stored` has it."""
    where = (box.agent_id, box.time_us, box.center, box.size_lwh, box.box_from_rpy, box.frame)
    world = world_box(scene, *where)
    turn = world.rotation
    return (*world.center, *world.size_lwh, turn.qw, turn.qx, turn.qy, turn.qz)


def _some(items: Sequence[str]) -> str:
    more = f" and {len(items) - 3} more" if len(items) > 3 else ""
    return ", ".join(items[:3]) + more


def _check_receivers(left: _Run, right: _Run) -> None:
    """The same scenes, then receivers: the first that differs is named. The samples are then the
    same too, because each run has one for every pose the receiver has now."""
    checks = (
        (1, "evaluated on the same scenes", "run the model and `coperceive eval run` for both on"),
        (2, "evaluated for the same receiving agents", "run both for the same agent on"),
    )
    for depth, what, advice in checks:
        only = {key[:depth] for key in left.frames} ^ {key[:depth] for key in right.frames}
        if only:
            named = ["/".join(map(str, key)) for key in sorted(only, key=str)]
            raise BudgetError(
                f"runs {left.run_id!r} and {right.run_id!r} were not {what} (only one of them has "
                f"{_some(named)}); {advice} the same prepared scenes"
            )


def _check_ground_truth(left: _Run, right: _Run) -> None:
    """The same boxes, and under one config also the same classes and ignored boxes. Where the
    configs differ, the note of ``eval compare`` already says that their effect is included."""
    same_config = left.rows[0].config == right.rows[0].config
    same = left.ground_truth.keys() == right.ground_truth.keys()
    if same and (not same_config or left.ground_truth == right.ground_truth):
        return
    advice = "run `coperceive eval run` again for both on the same prepared scenes"
    if left.source != right.source:
        advice = (
            "this protocol scores a fused and a single output against different boxes. Evaluate "
            "both again with a config that sets gt_scope: ego_only"
        )
    raise BudgetError(
        f"runs {left.run_id!r} and {right.run_id!r} were scored against different ground truth, "
        f"so their accuracy cannot be compared; {advice}"
    )


class _SceneTables:
    """The scenes without their points, and the stored point sizes, each read once."""

    def __init__(self, root: Path) -> None:
        self._directories = {path.name: path for path in scene_directories(root)}
        self._scenes: dict[str, Scene] = {}
        self._posed: dict[str, dict[str, frozenset[int]]] = {}
        self._points: dict[str, dict[str, object]] = {}

    def scene(self, scene_id: str) -> Scene:
        if scene_id not in self._scenes:
            self._scenes[scene_id] = read_scene(self._directories[scene_id], points=False)
        return self._scenes[scene_id]

    def posed(self, scene_id: str) -> dict[str, frozenset[int]]:
        if scene_id not in self._posed:
            self._posed[scene_id] = {
                agent.agent_id: frozenset(pose.time_us for pose in agent.poses)
                for agent in self.scene(scene_id).agents
            }
        return self._posed[scene_id]

    def measured(self, scene_id: str, run: _Run, root: Path) -> dict[str, object]:
        folder = self._directories[scene_id]
        if run.kind == BOXES:
            return measure_payloads(folder, scene_id, predictions_root=root, run_id=run.run_id)
        if scene_id not in self._points:
            self._points[scene_id] = measure_payloads(folder, scene_id)
        return self._points[scene_id]


def _sent(run: _Run, root: Path, scenes: _SceneTables) -> _Sent:
    if run.kind == NONE:
        return _Sent(totals=(0,) * len(run.frames), alone=len(run.frames))
    if run.kind == FEATURES:
        return _sent_features(run, root, scenes)
    if run.faulted:
        what = f"{KIND_LABELS[run.kind]} are measured from the stored scene and boxes"
        return _Sent(reason=f"the run has a fault spec, and {what}, not from what the faults left")
    try:
        return _sent_files(run, root, scenes)
    except PayloadError as error:
        raise BudgetError(f"what the agents of run {run.run_id!r} sent: {error}") from error


def _sent_features(run: _Run, root: Path, scenes: _SceneTables) -> _Sent:
    block = run.provenance.get("transmitted_features")
    if block is None:
        advice = "if its plugin can measure them (the OpenCOOD plugin: --option "
        advice += f"{WIDTH_OPTION}=32, which changes no box), run the model under a new run id"
        return _Sent(reason=f"the run has no transmitted sizes; {advice}")
    listed = cast(dict[str, object], block).get("scenes") if isinstance(block, dict) else None
    entries = cast(dict[str, object], listed) if isinstance(listed, dict) else {}
    scene_ids = sorted({key[0] for key in run.frames})
    again = f"run the model again for run {run.run_id!r} with --force and one {WIDTH_OPTION}"
    without = [scene_id for scene_id in scene_ids if scene_id not in entries]
    if without:
        raise BudgetError(
            f"run {run.run_id!r} has transmitted sizes for {len(scene_ids) - len(without)} of its "
            f"{len(scene_ids)} evaluated scenes (none for {_some(without)}), so its accuracy may "
            f"mix widths; {again}, then evaluate it"
        )
    try:
        sizes = [read_listed_sizes(root / run.run_id, name, entries[name]) for name in scene_ids]
    except TransmittedError as error:
        raise BudgetError(f"transmitted sizes of run {run.run_id!r}: {error}; {again}") from error
    head = sizes[0]
    for item in sizes[1:]:
        if item.bits != head.bits:
            what = f"mixes bit widths ({head.bits} in {head.scene_id}, {item.bits} in "
            what += f"{item.scene_id}), so its accuracy belongs to no single width"
        elif item.layers != head.layers:
            what = f"measured different layers in {head.scene_id} and {item.scene_id}"
        else:
            continue
        raise BudgetError(f"run {run.run_id!r} {what}; {again}, then evaluate it")
    by_frame = {
        (item.scene_id, frame.receiver, frame.time_us): frame
        for item in sizes
        for frame in item.frames
    }
    gaps = [f"{t} us in {scene}" for scene, _, t in run.frames if (scene, _, t) not in by_frame]
    of = f"{len(gaps)} of {len(run.frames)} scored frames"
    reason = f"{of} have no transmitted sizes for the receiver: {_some(gaps)}" if gaps else None
    for (scene_id, _receiver, time_us), frame in by_frame.items():
        gone = [a for a in frame.agents if time_us not in scenes.posed(scene_id).get(a, ())]
        if gone and not run.faulted:  # a fault can send an agent's earlier pose
            what = f"{gone[0]} sent features at {time_us} us and has no pose there"
            raise _scene_changed(run.run_id, scene_id, what)
    frames = [by_frame[key] for key in run.frames if key in by_frame]
    return _Sent(
        totals=tuple(frame.total_bytes for frame in frames),
        senders=tuple(sorted({agent for frame in frames for agent in frame.agents})),
        alone=sum(not frame.agents for frame in frames),
        reason=reason,
        bits=head.bits,
        layers=head.layers,
    )


def _sent_files(run: _Run, root: Path, scenes: _SceneTables) -> _Sent:
    """Boxes or raw points: what every other agent with a pose at the frame would send."""
    totals: list[int] = []
    senders: set[str] = set()
    alone = 0
    sizes: dict[FrameKey, int | None] = {}  # here the key is the sender's
    notes: dict[tuple[str, str], object] = {}
    for scene_id in sorted({key[0] for key in run.frames}):
        measured = scenes.measured(scene_id, run, root)
        for row in cast(list[dict[str, object]], measured["agents"]):
            agent, column = str(row["agent_id"]), cast(dict[str, object], row[run.kind])
            notes[scene_id, agent] = column["note"]
            values = cast(list[int | None], column["bytes"])
            for t, value in zip(cast(list[int], measured["times_us"]), values, strict=True):
                sizes[scene_id, agent, t] = value
    for scene_id, receiver, time_us in run.frames:
        others = [
            agent
            for agent, times in scenes.posed(scene_id).items()
            if agent != receiver
            and time_us in times
            and (run.agents is None or agent in run.agents)
        ]
        total = 0
        for agent in others:
            size = sizes[scene_id, agent, time_us]
            if size is None:
                gap = "no lidar sweep" if run.kind == RAW_POINTS else "no single box of any agent"
                why = notes[scene_id, agent] or f"{gap} is stored at {time_us} us"
                return _Sent(reason=f"agent {agent} in {scene_id}: {why}")
            total += size
        totals.append(total)
        senders.update(others)
        alone += not others
    return _Sent(totals=tuple(totals), senders=tuple(sorted(senders)), alone=alone)


def _checkpoint_md5(run: _Run) -> str | None:
    checkpoint = run.provenance.get("checkpoint")
    value = cast(dict[str, object], checkpoint).get("md5") if isinstance(checkpoint, dict) else None
    return value if isinstance(value, str) and value else None


def _identity(run: _Run) -> str:
    """What must be equal for two runs to be joined: the recorded settings without the width. The
    checkpoint counts by its MD5: a cluster job records the path of its own copy."""
    provenance = run.provenance
    recorded = provenance.get("options")
    options = cast(dict[str, object], recorded) if isinstance(recorded, dict) else {}
    # Only runs with a recorded checkpoint are asked about, so there is a path.
    path = cast(dict[str, object], provenance["checkpoint"]).get("path")
    kept = {k: v for k, v in options.items() if k != WIDTH_OPTION and v != path}
    environment = provenance.get("environment")
    installed = cast(dict[str, object], environment) if isinstance(environment, dict) else {}
    parts = {
        "checkpoint": _checkpoint_md5(run),
        "options": kept,
        "opencood": installed.get("opencood"),  # the installed version; its folder may be a copy
        "config": dict(run.rows[0].config or {}),
        "presets": [list(item) if item else None for item in recorded_presets(run.rows)],
        **{key: provenance.get(key) for key in _IDENTITY_KEYS},
    }
    return json.dumps(parts, sort_keys=True, default=str)


def _lines(runs: Sequence[_Run], sent: Sequence[_Sent]) -> tuple[list[list[str]], list[str]]:
    """The run ids to join, in order of width: runs that differ in the width alone."""
    groups: dict[str, list[tuple[int, str]]] = {}
    for run, item in zip(runs, sent, strict=True):
        # Faults that only perturbation.json names are in no compared record: never joined.
        if run.faulted and not isinstance(run.provenance.get("perturbation"), dict):
            continue
        if item.bits is not None and item.reason is None and _checkpoint_md5(run) is not None:
            groups.setdefault(_identity(run), []).append((item.bits, run.run_id))
    lines: list[list[str]] = []
    notes: list[str] = []
    for members in groups.values():
        if len({bits for bits, _run_id in members}) < len(members):
            named = ", ".join(repr(run_id) for _bits, run_id in members)
            why = "are of one checkpoint and repeat a bit width"
            notes.append(f"note: runs {named} {why}, so they are not joined by a line")
        elif len(members) > 1:
            lines.append([run_id for _bits, run_id in sorted(members)])
    return lines, notes


def _scene_json(scene_id: str, frames: Sequence[FrameKey]) -> dict[str, object]:
    receivers = [receiver for scene, receiver, _time_us in frames if scene == scene_id]
    return {"scene_id": scene_id, "receivers": sorted({*receivers}), "frames": len(receivers)}


def _run_json(
    run: _Run, item: _Sent, evaluated: Sequence[Row], thresholds: Sequence[float]
) -> dict[str, object]:
    totals = aggregate(run.rows, thresholds)
    measured = None
    if item.reason is None:
        measured = {
            "mean": sum(item.totals) / len(item.totals),
            "median": float(statistics.median(item.totals)),
            "maximum": max(item.totals),
            "total": sum(item.totals),
            "frames_without_sender": item.alone,
        }
    return {
        "run_id": run.run_id,
        "model": run.meta.model,
        "checkpoint_md5": _checkpoint_md5(run),
        "faulted": run.faulted,
        "input_noise": run.input_noise,
        "scored_output": run.source,
        "map": {threshold_key(t): totals[ap_column(t)] for t in thresholds},
        "ground_truth": totals["gt"],
        "payload": {
            "kind": run.kind,
            "from": run.declared_by,
            "bits": item.bits,
            "layers": None if item.layers is None else list(item.layers),
            "senders": list(item.senders) if item.reason is None else None,
        },
        "bytes_per_frame": measured,
        "not_measured": item.reason,
        "presets": [
            None if preset is None else {"id": preset[0], "sha256": preset[1]}
            for preset in recorded_presets(evaluated)
        ],
    }


def undrawn(document: Mapping[str, object]) -> list[str]:
    """The runs without a point: no measured size, or no accuracy (no ground truth)."""
    evaluation = cast(dict[str, object], document["evaluation"])
    key = threshold_key(cast(float, evaluation["plot_threshold"]))
    return [
        str(run["run_id"])
        for run in cast(list[dict[str, object]], document["runs"])
        if run["bytes_per_frame"] is None or cast(dict[str, object], run["map"])[key] is None
    ]


def warned(document: Mapping[str, object]) -> list[str]:
    """What the caption and the figure say about ``warnings``: one sentence per kind."""
    kinds = {item["kind"] for item in cast(list[dict[str, object]], document["warnings"])}
    sentences = {
        PRESET_WARNING: "The runs were not all scored under one evaluation preset.",
        SCENE_WARNING: "Some scenes were prepared again between the runs, or it is not known "
        "whether they were.",
    }
    return [text for kind, text in sentences.items() if kind in kinds]


def _caption(document: Mapping[str, object]) -> str:
    evaluation = cast(dict[str, object], document["evaluation"])
    protocol = cast(dict[str, object], evaluation["protocol"])
    runs = cast(list[dict[str, object]], document["runs"])
    scenes = len(cast(list[object], document["scenes"]))
    parts = [
        f"Accuracy against the bytes per frame that the other agents send the receiver, over "
        f"{document['frames']} frames of {scenes} scene{'s' if scenes != 1 else ''}.",
        f"Protocol: {protocol['label']}.",
        "The receiver's own data is not counted, and a frame with no sender counts as 0 bytes.",
        "Different checkpoints are different training runs, so their points are never joined; a "
        "line joins runs of one checkpoint whose recorded settings differ in the bit width alone.",
    ]
    if not evaluation["same_config"]:
        parts.append("The runs were not all scored with the same config; see the notes.")
    first = cast(list[dict[str, object] | None], runs[0]["presets"])
    warnings = cast(list[dict[str, object]], document["warnings"])
    one_preset = all(item["kind"] != PRESET_WARNING for item in warnings)
    if one_preset and first[0] is not None:
        parts.append(f"Evaluation preset: {first[0]['id']}.")
    parts += warned(document)
    faulted = [str(run["run_id"]) for run in runs if run["faulted"]]
    if faulted:
        parts.append(f"Run with a fault spec: {', '.join(faulted)}.")
    noisy = [f"{run['run_id']} ({run['input_noise']})" for run in runs if run["input_noise"]]
    if noisy:
        parts.append(f"Run whose plugin added noise to its inputs: {', '.join(noisy)}.")
    left_out = undrawn(document)
    if left_out:
        parts.append(f"Without a point: {', '.join(left_out)}.")
    return " ".join(parts)
