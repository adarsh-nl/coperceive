# SPDX-License-Identifier: Apache-2.0
"""Agent contribution (``coperceive eval contribution``) on synthetic scenes and runs.

The hand-built scene has an ego, a cooperating car (``car-b``) with a pose in both frames
and a roadside unit (``rsu``) with a pose in the first frame only. The ego's ground truth
is three cars, A, B and C, at both times. Every number the tests expect is worked out by
hand in the comments, from the evaluation's own rules: statuses at the display threshold
0.5, the score threshold 0.3, per-frame ranking and the all-point AP. The plan is checked
end to end with the fake model plugin of the tests.
"""

from __future__ import annotations

import copy
import csv
import io
import json
import os
import shlex
import shutil
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest
from coperceive.cli import build_parser, main
from coperceive.diagnostics import shared_objects
from coperceive.errors import CoperceiveError
from coperceive.evaluation.contribution import (
    SIDES,
    ContributionError,
    Plan,
    check_document,
    contribution_report,
    csv_header,
    csv_text,
    document_text,
    drop_spec,
    dropped_agent,
    leave_one_out_run_id,
    plan_runs,
    render_plan,
)
from coperceive.evaluation.predictions import PredictionBox, RunMeta, write_run
from coperceive.evaluation.schemautil import SchemaError, validate_schema
from coperceive.model import (
    SCHEMA_VERSION,
    Agent,
    AgentType,
    Annotation,
    BoxFrame,
    Clock,
    Scene,
    StampedPose,
)
from coperceive.models.batch import RunOptions, run_batch
from coperceive.models.spec import load_manifest, manifest_sha256
from coperceive.robustness.apply import AgentDecision, decide
from coperceive.robustness.spec import (
    AgentFaults,
    PerturbationError,
    PerturbationSpec,
    load_perturbation,
)
from coperceive.se3 import SE3
from coperceive.store import write_scene

from tests.cooperative import cooperative_scene
from tests.fake_model_plugin import MANIFEST as FAKE
from tests.fault_boundary import SCENE_ID, fake_manifest, rsu_first_scene

ROOT = Path(__file__).parents[1]
SCHEMA = json.loads((ROOT / "docs/spec/contribution.schema.json").read_text(encoding="utf-8"))
FAULTS = json.loads((ROOT / "docs/spec/fault-spec.schema.json").read_text(encoding="utf-8"))
DIGEST = manifest_sha256(load_manifest(FAKE))
SCENE = "hand"
T0, T1 = 0, 100_000
CAR = (4.0, 2.0, 1.5)
A, B, C = (10.0, 0.0), (20.0, 0.0), (30.0, 0.0)
X, Y = (0.0, 50.0), (0.0, -50.0)  # no ground truth there: false positives
C_MOVED = (31.0, 0.0)  # 1 m from C: BEV IoU (3 x 2) / (8 + 8 - 6) = 0.6, tp at 0.5, fp at 0.7
Box = tuple[int, tuple[float, float], float]
AT_T1: list[Box] = [(T1, A, 0.9), (T1, B, 0.8), (T1, C, 0.7)]
CLEAN: list[Box] = [(T0, A, 0.9), (T0, B, 0.8), (T0, C, 0.7), (T0, X, 0.6), *AT_T1]
WITHOUT_CAR_B: list[Box] = [(T0, A, 0.9), (T0, C_MOVED, 0.7), (T0, X, 0.6), (T0, Y, 0.5), *AT_T1]
WITHOUT_RSU: list[Box] = [(T0, A, 0.9), (T0, B, 0.8), (T0, C, 0.7), (T1, A, 0.9), (T1, B, 0.8)]


def _scene(scene_id: str = SCENE) -> Scene:
    identity = SE3.identity()

    def poses(times: tuple[int, ...], y: float) -> tuple[StampedPose, ...]:
        return tuple(StampedPose(t, identity.translation(0.0, y, 0.0)) for t in times)

    agents = (
        Agent("ego", AgentType.VEHICLE, poses((T0, T1), 0.0), (("name", "car"),)),
        Agent("car-b", AgentType.VEHICLE, poses((T0, T1), 30.0), (("name", "car"),)),
        Agent("rsu", AgentType.INFRASTRUCTURE, poses((T0,), -30.0), (("site", "pole"),)),
    )
    annotations = tuple(
        Annotation("ego", t, name, "car", (x, y, 0.0), CAR, identity, None, BoxFrame.WORLD)
        for t in (T0, T1)
        for name, (x, y) in (("a", A), ("b", B), ("c", C))
    )
    clock = Clock("us", "synthetic contribution scene")
    objects = shared_objects(annotations)
    return Scene(SCHEMA_VERSION, scene_id, "world", clock, agents, (), annotations, objects)


def _box(time_us: int, centre: tuple[float, float], score: float, scene_id: str) -> PredictionBox:
    x, y = centre
    return PredictionBox(
        scene_id,
        "ego",
        "fused",
        time_us,
        "car",
        score,
        None,
        (x, y, 0.0),
        CAR,
        SE3.identity(),
        BoxFrame.WORLD,
    )


def _provenance(perturbation: PerturbationSpec | None = None) -> dict[str, object]:
    out: dict[str, object] = {
        "plugin": "fake",
        "plugin_version": "0.0.1",
        "model": "default",
        "manifest_sha256": DIGEST,
        "options": {"checkpoint": "weights.pth"},
        "checkpoint": {"path": "weights.pth", "size": 1, "mtime_ns": 0, "md5": "a" * 32},
        "status": "complete",
        "reason": None,
        "completed_scenes": [SCENE],
    }
    if perturbation is not None:
        out["perturbation"] = perturbation.to_json()
    return out


def _frames(scene_id: str, dropped: str | None) -> dict[str, object]:
    """``frames.json`` as `model run` writes it: per ego pose time, the agents with a pose."""
    scene = _scene(scene_id)
    frames: list[dict[str, object]] = []
    for time_us in scene.pose_times("ego"):
        listed = [a.agent_id for a in scene.agents if time_us in scene.pose_times(a.agent_id)]
        entries = [{"agent_id": name, "present": name != dropped} for name in listed]
        frames.append({"time_us": time_us, "agents": entries})
    return {"ego_agent_id": "ego", "frames": frames}


def _write(
    root: Path,
    run_id: str,
    boxes: list[Box],
    provenance: dict[str, object] | None,
    *,
    scenes: tuple[str, ...] = (SCENE,),
    extra: tuple[PredictionBox, ...] = (),
) -> None:
    """A run as `model run` leaves it (run.json, boxes, the ego in frames.json), evaluated."""
    predictions = root / "predictions"
    sources = (("fused", "cooperative"), ("single", "own sensors"))
    meta = RunMeta(run_id, "hand fusion 1.0", "constant", ("car",), sources, "2026-12-22T00:00:00Z")
    rows = [_box(t, centre, score, scene) for scene in scenes for t, centre, score in boxes]
    write_run(predictions, run_id, replace(meta, provenance=provenance), [*rows, *extra])
    if provenance is not None and "perturbation" in provenance:
        dropped = dropped_agent(provenance["perturbation"])
        for scene_id in scenes:
            path = predictions / run_id / "perturbed" / scene_id / "frames.json"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(_frames(scene_id, dropped)), encoding="utf-8")
    main(["eval", "run", run_id, "--root", str(root)])


@pytest.fixture
def hand(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> Path:
    root = tmp_path / "scenes"
    write_scene(_scene(), root / SCENE)
    _write(root, "clean", CLEAN, _provenance())
    _write(root, "clean-without-car-b", WITHOUT_CAR_B, _provenance(drop_spec("car-b")))
    _write(root, "clean-without-rsu", WITHOUT_RSU, _provenance(drop_spec("rsu")))
    capsys.readouterr()
    return root


RUNS = ["clean-without-car-b", "clean-without-rsu"]


def _report(
    root: Path, runs: list[str] = RUNS, clean: str = "clean", moved_m: float = 0.5
) -> dict[str, object]:
    predictions = root / "predictions"
    return contribution_report(root, predictions, clean, runs, manifest_file=FAKE, moved_m=moved_m)


def _d(value: object) -> dict[str, object]:
    assert isinstance(value, dict)
    return cast(dict[str, object], value)


def _l(value: object) -> list[object]:
    assert isinstance(value, list)
    return cast(list[object], value)


def _agents(document: dict[str, object]) -> dict[str, dict[str, object]]:
    return {str(_d(item)["agent_id"]): _d(item) for item in _l(document["agents"])}


def _only_output(agent: dict[str, object]) -> dict[str, object]:
    (scene,) = _l(agent["scenes"])
    (output,) = _l(_d(scene)["outputs"])
    return _d(output)


def _metrics(item: dict[str, object], side: str) -> tuple[object, ...]:
    metrics = _d(item[side])
    ap = _d(metrics["ap"])
    return (
        *(metrics[key] for key in ("tp", "fp", "miss", "precision", "recall")),
        ap["0.5"],
        ap["0.7"],
    )


def _changes(output: dict[str, object]) -> list[tuple[object, ...]]:
    keys = ("change", "time_us", "agent_present", "row_all", "row_without")
    keys += ("status_all", "status_without", "shift_m")
    return [tuple(_d(item)[key] for key in keys) for item in _l(output["changes"])]


# --- the fault spec ----------------------------------------------------------------------


def test_drop_is_one_recorded_field_of_fault_spec_version_2() -> None:
    spec = drop_spec("car 2")
    assert spec.to_json() == {
        "format": "coperceive-fault-spec",
        "format_version": 2,
        "seed": 0,
        "latency_frames": None,
        "latency_ms": None,
        "packet_loss": None,
        "pose_noise_xy": None,
        "pose_noise_yaw": None,
        "max_agents": None,
        "agent_dropout": None,
        "agents": {"car 2": {"drop": True}},
    }
    text = spec.canonical()
    assert text == (
        '{"agents":{"car 2":{"drop":true}},"format":"coperceive-fault-spec",'
        '"format_version":2,"seed":0}'
    )
    assert load_perturbation(text) == spec
    assert load_perturbation(shlex.split(shlex.quote(text))[0]) == spec
    validate_schema(spec.to_json(), FAULTS)
    assert dropped_agent(spec.to_json()) == "car 2"
    # drop false is the same as no drop: no block is left, so the spec is version 1.
    assert PerturbationSpec.from_json({"agents": {"car-2": {"drop": False}}}).version == 1
    with pytest.raises(PerturbationError, match="drop leaves the agent out of the frame"):
        PerturbationSpec.from_json({"agents": {"car-2": {"drop": True, "pose_offset_x": 1.0}}})
    with pytest.raises(PerturbationError, match="drop must be true or false"):
        PerturbationSpec.from_json({"agents": {"car-2": {"drop": 1}}})
    with pytest.raises(SchemaError):
        validate_schema({**spec.to_json(), "agents": {"car 2": {"drop": False}}}, FAULTS)


def test_only_a_spec_that_drops_one_agent_and_nothing_else_counts_as_leave_one_out() -> None:
    dropping = (("rsu", AgentFaults(drop=True)),)
    assert dropped_agent(PerturbationSpec(seed=5, agents=dropping).to_json()) == "rsu"
    noisy = PerturbationSpec(pose_noise_xy=0.2, agents=dropping)
    two = PerturbationSpec(agents=(*dropping, ("car-b", AgentFaults(drop=True))))
    offset = PerturbationSpec(agents=(("rsu", AgentFaults(pose_offset_x=1.0)),))
    for other in (noisy, two, offset, PerturbationSpec(agent_dropout=1.0)):
        assert dropped_agent(other.to_json()) is None
    assert dropped_agent(None) is None and dropped_agent({"agents": 3}) is None


def test_decide_leaves_out_the_dropped_agent_and_no_draw_of_another_agent_moves() -> None:
    scene = _scene()
    noisy = PerturbationSpec(seed=3, pose_noise_xy=0.5, pose_noise_yaw=2.0)
    dropping = replace(noisy, agents=(("car-b", AgentFaults(drop=True)),))
    base = {item.agent_id: item for item in decide(scene, T0, noisy, "ego")}
    new = {item.agent_id: item for item in decide(scene, T0, dropping, "ego")}
    assert new["car-b"] == AgentDecision("car-b", False, False, None, None)
    # car-b draws before rsu in scene order; rsu's noisy pose is the one without the block.
    assert new["rsu"] == base["rsu"]
    assert new["rsu"].pose != scene.agent("rsu").poses[0].world_from_body
    assert new["ego"] == base["ego"]
    with pytest.raises(PerturbationError, match="is the ego"):
        decide(scene, T0, drop_spec("ego"), "ego")


def test_leave_one_out_run_ids_are_run_ids() -> None:
    assert leave_one_out_run_id("clean", "-1") == "clean-without--1"
    odd = leave_one_out_run_id("clean", "car 2/ü")
    assert odd.startswith("clean-without-agent-") and len(odd) == len("clean-without-agent-") + 12
    assert odd.replace("-", "").replace("_", "").isalnum() and odd.isascii()


# --- the comparison: the hand-built case --------------------------------------------------


def test_the_hand_built_case_gives_the_numbers_worked_out_by_hand(hand: Path) -> None:
    document = _report(hand)
    agents = _agents(document)
    assert list(agents) == ["car-b", "rsu"]
    assert _d(document["evaluation"])["thresholds"] == [0.5, 0.7]

    car_b = agents["car-b"]
    # car-b has a pose in both frames: |F| = 2. Clean: A, B, C twice are tp, X is fp: 6 tp,
    # 1 fp. Without car-b: A, the moved C, and A, B, C at t1 are tp; X and Y fp: 5 tp, 2 fp.
    # N = (6 - 5) - (1 - 2) = 2, V = 2 / 2 = 1.0 detection per frame.
    assert (car_b["frames_with_agent"], car_b["net_detections"], car_b["measure"]) == (2, 2, 1.0)
    counts = {"kept": 5, "moved": 1, "lost": 1, "gained": 1, "changed_without_agent": 0}
    assert car_b["counts"] == counts
    output = _only_output(car_b)
    assert (output["agent_id"], output["source"], output["frames"]) == ("ego", "fused", 2)
    assert output["ego_result"] is True
    # Rows of boxes.parquet: clean A0 B1 C2 X3 at t0; without car-b A0 C'1 X2 Y3 at t0.
    assert _changes(output) == [
        ("moved", T0, True, 2, 1, "tp", "tp", 1.0),
        ("lost", T0, True, 1, None, "tp", None, None),
        ("gained", T0, True, None, 3, None, "fp", None),
    ]
    # Clean AP walk (t0 then t1, by score): tp tp tp fp tp tp tp, n_gt 6: the envelope is
    # 1 up to recall 3/6, then 6/7: AP = 3/6 + 3/6 * 6/7 = 13/14 at both thresholds.
    clean = (6, 1, 0, 6 / 7, 1.0, 13 / 14, 13 / 14)
    # Without car-b at 0.5: tp tp fp fp tp tp tp: AP = 2/6 + 3/6 * 5/7 = 29/42. At 0.7 the
    # moved C is fp: tp fp fp fp tp tp tp: AP = 1/6 + 3/6 * 4/7 = 19/42.
    without = (5, 2, 1, 5 / 7, 5 / 6, 29 / 42, 19 / 42)
    assert _metrics(output, "all") == pytest.approx(clean)
    assert _metrics(output, "without") == pytest.approx(without)
    difference = (1, -1, -1, 1 / 7, 1 / 6, 5 / 21, 10 / 21)
    assert _metrics(output, "difference") == pytest.approx(difference)
    # One scene and one output: the pooled agent values are the output's.
    for side in ("all", "without", "difference"):
        assert _metrics(car_b, side) == pytest.approx(_metrics(output, side))

    rsu = agents["rsu"]
    # rsu has a pose at t0 only: |F| = 1. At t0 both runs find A, B, C; only the clean run
    # has X: N = (3 - 3) - (1 - 0) = -1, V = -1.0. C at t1 is lost although rsu is absent.
    assert (rsu["frames_with_agent"], rsu["net_detections"], rsu["measure"]) == (1, -1, -1.0)
    counts = {"kept": 5, "moved": 0, "lost": 2, "gained": 0, "changed_without_agent": 1}
    assert rsu["counts"] == counts
    output = _only_output(rsu)
    assert _changes(output) == [
        ("lost", T0, True, 3, None, "fp", None, None),
        ("lost", T1, False, 6, None, "tp", None, None),
    ]
    # Without rsu: five tp in a row out of 6: AP = 5/6 at both thresholds.
    assert _metrics(output, "without") == pytest.approx((5, 0, 1, 1.0, 5 / 6, 5 / 6, 5 / 6))
    difference = (1, 1, -1, -1 / 7, 1 / 6, 2 / 21, 2 / 21)
    assert _metrics(output, "difference") == pytest.approx(difference)
    for agent in (car_b, rsu):
        assert agent["scenes_not_run"] == [] and _d(_l(agent["scenes"])[0])["ego"] == "ego"


def test_each_output_metric_is_the_one_in_the_runs_own_metrics_json(hand: Path) -> None:
    document = _report(hand)
    for run_id, side, agent in (
        ("clean", "all", "car-b"),
        ("clean-without-car-b", "without", "car-b"),
        ("clean-without-rsu", "without", "rsu"),
    ):
        stored = json.loads(
            (hand / "predictions" / run_id / SCENE / "metrics.json").read_text(encoding="utf-8")
        )
        (entry,) = stored["outputs"]
        metrics = _d(_only_output(_agents(document)[agent])[side])
        assert {key: metrics[key] for key in ("tp", "fp", "miss")} == {
            key: entry["totals"][key] for key in ("tp", "fp", "miss")
        }
        assert metrics["ap"] == {key: entry["ap"][key]["mean"] for key in ("0.5", "0.7")}


def test_the_document_and_the_table_are_the_same_bytes_every_time(
    hand: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    written: list[tuple[bytes, bytes]] = []
    for order in (RUNS, RUNS, RUNS[::-1]):
        target = tmp_path / f"out{len(written)}"
        argv = ["eval", "contribution", "report", "clean", *order, "--root", str(hand)]
        argv += ["--manifest", str(FAKE)]
        files = (target.with_suffix(".json"), target.with_suffix(".csv"))
        main([*argv, "--json", str(files[0]), "--csv", str(files[1])])
        written.append((files[0].read_bytes(), files[1].read_bytes()))
    assert written[0] == written[1] == written[2]
    out = capsys.readouterr().out
    assert "measure: net detections added, in detections per frame" in out
    assert "car-b\tclean-without-car-b\t2\t5\t1\t1\t1\t1.000\t0.929/0.690/0.238\t" in out
    assert "note: 1 listed boxes changed in frames where agent 'rsu' was not left out" in out
    argv = ["eval", "contribution", "report", "clean", *RUNS, "--root", str(hand)]
    main([*argv, "--manifest", str(FAKE), "--json"])
    assert capsys.readouterr().out.encode("utf-8") == written[0][0]


def test_the_schema_and_the_checker_accept_the_document_and_refuse_a_damaged_copy(
    hand: Path,
) -> None:
    document = json.loads(document_text(_report(hand)))
    validate_schema(document, SCHEMA)
    assert check_document(document) == []

    def change(item: dict[str, object]) -> None:
        output = _only_output(_agents(item)["car-b"])
        _d(_l(output["changes"])[0])["change"] = "teleported"

    damages: list[Callable[[dict[str, object]], object]] = [
        change,
        lambda item: item.pop("measure"),
        lambda item: _d(_agents(item)["rsu"]["counts"]).update(kept=-1),
        lambda item: _d(item["evaluation"]).update(preset="none"),
        lambda item: _agents(item)["rsu"].update(surprise=1),
        lambda item: item.update(format_version=2),
    ]
    for damage in damages:
        damaged = copy.deepcopy(document)
        damage(damaged)
        with pytest.raises(SchemaError):
            validate_schema(damaged, SCHEMA)
        assert check_document(damaged) != []


def test_the_csv_holds_the_numbers_of_the_json(hand: Path) -> None:
    document = _report(hand)
    text = csv_text(document)
    rows = list(csv.DictReader(io.StringIO(text)))
    assert text.splitlines()[0] == ",".join(csv_header(["0.5", "0.7"]))
    assert [(row["agent_id"], row["scene_id"]) for row in rows] == [
        ("car-b", SCENE),
        ("car-b", "all"),
        ("rsu", SCENE),
        ("rsu", "all"),
    ]
    for row in rows:
        agent = _agents(document)[row["agent_id"]]
        item = _only_output(agent) if row["scene_id"] == SCENE else agent
        assert row["run"] == agent["run"]
        assert row["output_agent_id"] == ("ego" if row["scene_id"] == SCENE else "")
        assert row["ego_result"] == ("true" if row["scene_id"] == SCENE else "")
        for column in ("frames_with_agent", "net_detections", "measure"):
            assert json.loads(row[column]) == item[column]
        for column, value in _d(item["counts"]).items():
            assert json.loads(row[column]) == value
        for side in ("all", "without", "difference"):
            metrics = _d(item[side])
            for key in ("tp", "fp", "miss", "precision", "recall"):
                cell = row[f"{key}_{side}"]
                assert (None if cell == "" else json.loads(cell)) == metrics[key]
            for key, value in _d(metrics["ap"]).items():
                assert json.loads(row[f"ap_{key}_{side}"]) == value
    assert rows[0]["frames"] == rows[1]["frames"] == "2"


# --- refusals ----------------------------------------------------------------------------


def _edit_run(root: Path, run_id: str, **changes: object) -> None:
    path = root / "predictions" / run_id / "run.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    provenance = document["provenance"]
    for key, value in changes.items():
        if value is None:
            provenance.pop(key, None)
        else:
            provenance[key] = value
    path.write_text(json.dumps(document), encoding="utf-8")


def _edit_json(path: Path, **changes: object) -> None:
    document = json.loads(path.read_text(encoding="utf-8"))
    document.update(changes)
    path.write_text(json.dumps(document), encoding="utf-8")


def _second_scene(root: Path) -> list[str]:
    write_scene(_scene("hand2"), root / "hand2")
    provenance = _provenance(drop_spec("rsu"))
    provenance["completed_scenes"] = [SCENE, "hand2"]
    _write(root, "two-scenes", WITHOUT_RSU, provenance, scenes=(SCENE, "hand2"))
    return ["two-scenes"]


def _clean_has_another_scene(root: Path) -> None:
    write_scene(_scene("hand2"), root / "hand2")
    _write(root, "clean", CLEAN, _provenance(), scenes=("hand2",))


def _drops_the_ego(root: Path) -> list[str]:
    _write(root, "drops-ego", CLEAN, _provenance(drop_spec("ego")))
    return ["drops-ego"]


def _another_output(root: Path) -> list[str]:
    single = replace(_box(T0, A, 0.9, SCENE), agent_id="car-b", source="single")
    _write(root, "more", WITHOUT_RSU, _provenance(drop_spec("rsu")), extra=(single,))
    return ["more"]


WITHOUT_RSU_DIR = ("predictions", "clean-without-rsu", SCENE)
REFUSALS: list[tuple[str, Callable[[Path], list[str] | None], str]] = [
    (
        "not evaluated",
        lambda root: root.joinpath(*WITHOUT_RSU_DIR, "metrics.json").unlink() and None,
        "has no evaluated scene",
    ),
    (
        "clean run faulted",
        lambda root: _edit_run(root, "clean", perturbation=drop_spec("rsu").to_json()),
        "was made with a fault spec",
    ),
    (
        "spec does more",
        lambda root: _edit_run(
            root,
            "clean-without-rsu",
            perturbation=replace(drop_spec("rsu"), pose_noise_xy=0.2).to_json(),
        ),
        "does not drop exactly one agent",
    ),
    (
        "no spec",
        lambda root: _edit_run(root, "clean-without-rsu", perturbation=None),
        "does not drop exactly one agent",
    ),
    (
        "same agent twice",
        lambda root: _edit_run(
            root, "clean-without-rsu", perturbation=drop_spec("car-b").to_json()
        ),
        "both drop agent 'car-b'",
    ),
    (
        "model",
        lambda root: _edit_run(root, "clean-without-rsu", model="other"),
        "their model differs",
    ),
    (
        "checkpoint",
        lambda root: _edit_run(root, "clean-without-rsu", checkpoint={"md5": "b" * 32}),
        "their checkpoint md5 differs",
    ),
    (
        "options",
        lambda root: _edit_run(root, "clean-without-rsu", options={"checkpoint": "other.pth"}),
        "their options differs",
    ),
    (
        "config",
        lambda root: main(
            ["eval", "run", "clean-without-rsu", "--root", str(root), "--protocol", "legacy"]
        ),
        "evaluated under different configs",
    ),
    (
        "preset",
        lambda root: _edit_json(
            root.joinpath(*WITHOUT_RSU_DIR, "metrics.json"), preset={"id": "p", "sha256": "0" * 64}
        ),
        "not scored under the same evaluation preset",
    ),
    (
        "partial",
        lambda root: _edit_run(root, "clean-without-rsu", status="partial", reason="timeout"),
        "did not run every scene it was given \\(timeout\\)",
    ),
    (
        "completed but not evaluated",
        lambda root: _edit_run(root, "clean-without-rsu", completed_scenes=[SCENE, "ghost"]),
        "scene 'ghost' of run 'clean-without-rsu' is not evaluated",
    ),
    ("scene not in the clean run", _second_scene, "'hand2' is not an evaluated scene of the clean"),
    (
        "scene missing",
        _clean_has_another_scene,
        "did not run scene 'hand2', in which agent 'car-b' cooperates",
    ),
    (
        "no frames.json",
        lambda root: root.joinpath(
            "predictions", "clean-without-rsu", "perturbed", SCENE, "frames.json"
        ).unlink(),
        "has no readable perturbed/hand/frames.json",
    ),
    (
        "frames.json without frames",
        lambda root: _edit_json(
            root / "predictions/clean-without-rsu/perturbed/hand/frames.json", frames=None
        ),
        "names no ego or no frames",
    ),
    (
        "egos differ",
        lambda root: _edit_json(
            root / "predictions/clean-without-rsu/perturbed/hand/frames.json", ego_agent_id="car-b"
        ),
        "kept agent 'car-b' as the ego of scene 'hand', but the plan keeps 'ego'",
    ),
    (
        "drops the ego",
        _drops_the_ego,
        "out in scene 'hand', which the plan does not do \\(the agent is the ego there\\)",
    ),
    ("another output", _another_output, "the scored outputs differ"),
    (
        "agents named",
        lambda root: _edit_run(root, "clean-without-rsu", agents=["ego"]),
        'their agents differs \\(null vs \\["ego"\\]\\)',
    ),
    (
        "clean run with agents named",
        lambda root: _edit_run(root, "clean", agents=["ego", "rsu"]),
        "run 'clean' was made with --agents .*the clean run of a contribution set must leave",
    ),
]


@pytest.mark.parametrize(("case", "damage", "message"), REFUSALS, ids=[r[0] for r in REFUSALS])
def test_runs_that_do_not_belong_together_are_refused(
    hand: Path, case: str, damage: Callable[[Path], list[str] | None], message: str
) -> None:
    runs = damage(hand) or RUNS
    with pytest.raises(ContributionError, match=message):
        _report(hand, runs)


def test_runs_that_do_not_record_their_agents_get_one_note(
    hand: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def recorded(run_id: str) -> None:
        path = hand / "predictions" / run_id / "run.json"
        document = json.loads(path.read_text(encoding="utf-8"))
        document["provenance"]["agents"] = None
        path.write_text(json.dumps(document), encoding="utf-8")

    report = ["eval", "contribution", "report", "clean", *RUNS, "--root", str(hand)]
    report += ["--manifest", str(FAKE), "--json", "-"]
    planned = "# note (not in run.json): the agents of 'clean': an earlier coperceive wrote"
    main(report)
    unknown = capsys.readouterr()
    names = ", ".join(repr(run_id) for run_id in ("clean", *RUNS))
    assert unknown.err.startswith(f"note (not in run.json): the agents of {names}: an earlier")
    assert "scenes were made with different --agents" in unknown.err
    predictions = hand / "predictions"
    assert planned in render_plan(plan_runs(hand, predictions, "clean", manifest_file=FAKE))
    for run_id in ("clean", *RUNS):
        recorded(run_id)
    main(report)
    known = capsys.readouterr()
    assert known.err == "" and known.out == unknown.out  # the document is the same
    assert planned not in render_plan(plan_runs(hand, predictions, "clean", manifest_file=FAKE))


def test_a_run_scored_on_another_preparation_of_the_scene_is_named(
    hand: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    scene = _scene()
    first, *others = scene.annotations
    write_scene(replace(scene, annotations=(replace(first, visibility=1.0), *others)), hand / SCENE)
    main(["eval", "run", RUNS[1], "--root", str(hand)])
    capsys.readouterr()
    report = ["eval", "contribution", "report", "clean", *RUNS, "--root", str(hand)]
    main([*report, "--manifest", str(FAKE), "--json", "-"])
    said = capsys.readouterr().err.splitlines()
    warnings = [line for line in said if line.startswith("warning:")]
    assert len(warnings) == 1  # the other run was scored on the scene of the clean run
    assert f"runs 'clean' and {RUNS[1]!r} were scored on different preparations" in warnings[0]


def test_bad_arguments_are_refused(hand: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(ContributionError, match="--moved-m is -1.0"):
        _report(hand, moved_m=-1.0)
    with pytest.raises(ContributionError, match="name the clean run once"):
        _report(hand, ["clean-without-rsu", "clean-without-rsu"])
    with pytest.raises(ContributionError, match="name the clean run once"):
        _report(hand, ["clean"])
    with pytest.raises(SystemExit) as stopped:
        argv = ["eval", "contribution", "report", "clean", "nothing", "--root", str(hand)]
        main([*argv, "--manifest", str(FAKE)])
    assert stopped.value.code == 1
    assert "nothing" in capsys.readouterr().err


def _boxes(*items: tuple[str, str, tuple[float, float], float]) -> tuple[PredictionBox, ...]:
    """Boxes at t0 of other outputs: (agent, source, centre, score)."""
    out = (replace(_box(T0, c, score, SCENE), agent_id=a, source=s) for a, s, c, score in items)
    return tuple(out)


def test_the_agent_totals_cover_the_egos_result_and_nothing_else(hand: Path) -> None:
    # The hand-built runs with two more outputs. car-b's own output (car-b has no ground
    # truth of its own, so each of its boxes is a false positive) gains a false positive
    # without rsu: (0 - 0) - (1 - 2) = +1. The ego's own output keeps its box at A, moved
    # 1 m sideways: BEV IoU (4 x 1) / (8 + 8 - 4) = 1/3, so tp becomes fp: (1 - 0) - (0 - 1)
    # = +2. With --moved-m 2 that box is kept, and listed because its status changed.
    near, far, shifted = (5.0, 30.0), (-5.0, 30.0), (10.0, 1.0)
    clean = _boxes(("car-b", "single", near, 0.6), ("ego", "single", A, 0.9))
    without = _boxes(
        ("car-b", "single", near, 0.6),
        ("car-b", "single", far, 0.5),
        ("ego", "single", shifted, 0.9),
    )
    _write(hand, "both", CLEAN, _provenance(), extra=clean)
    _write(hand, "both-without-rsu", WITHOUT_RSU, _provenance(drop_spec("rsu")), extra=without)
    rsu = _agents(_report(hand, ["both-without-rsu"], clean="both", moved_m=2.0))["rsu"]
    # Neither output is the ego's result (its fused output), so rsu's totals are those of
    # the hand-built case: |F| = 1, N = -1, V = -1.0, and the same counts.
    assert (rsu["frames_with_agent"], rsu["net_detections"], rsu["measure"]) == (1, -1, -1.0)
    counts = {"kept": 5, "moved": 0, "lost": 2, "gained": 0, "changed_without_agent": 1}
    assert rsu["counts"] == counts
    (scene,) = _l(rsu["scenes"])
    outputs = {(o["agent_id"], o["source"]): o for o in map(_d, _l(_d(scene)["outputs"]))}
    assert {key: item["ego_result"] for key, item in outputs.items()} == {
        ("car-b", "single"): False,
        ("ego", "fused"): True,
        ("ego", "single"): False,
    }
    own = outputs[("car-b", "single")]
    assert (own["frames_with_agent"], own["net_detections"], own["measure"]) == (1, 1, 1.0)
    # Rows: CLEAN's seven boxes come first in boxes.parquet, then the extra ones.
    assert _changes(own) == [("gained", T0, True, None, 6, None, "fp", None)]
    ego_own = outputs[("ego", "single")]
    assert (ego_own["net_detections"], _d(ego_own["counts"])["kept"]) == (2, 1)
    assert _changes(ego_own) == [("kept", T0, True, 8, 7, "tp", "fp", 1.0)]
    for side in SIDES:
        assert _metrics(rsu, side) == pytest.approx(_metrics(outputs[("ego", "fused")], side))


def test_a_scene_whose_fused_output_is_not_the_egos_is_not_planned_or_compared(
    hand: Path,
) -> None:
    # In scene hand2 the fused boxes are car-b's: the model chose an ego of its own, while a
    # faulted run keeps the first agent, "ego" (whose fused output is scored there too, as an
    # output of the run, without a box). Leaving an agent out there would compare car-b's
    # result, so the plan leaves the scene out and the report refuses a run of it.
    write_scene(_scene("hand2"), hand / "hand2")
    skewed = tuple(replace(_box(t, c, score, "hand2"), agent_id="car-b") for t, c, score in CLEAN)
    _write(hand, "skew", CLEAN, _provenance(), extra=skewed)
    plan = plan_runs(hand, hand / "predictions", "skew", manifest_file=FAKE)
    assert [(s.scene_id, s.model_ego, s.dropped) for s in plan.scenes] == [
        (SCENE, None, ("car-b", "rsu")),
        ("hand2", "car-b", ()),
    ]
    assert [run.scene_ids for run in plan.runs] == [(SCENE,), (SCENE,)]
    line = "# scene 'hand2': not planned: its fused output is that of agent 'car-b', while"
    assert line in render_plan(plan)
    provenance = _provenance(drop_spec("rsu"))
    provenance["completed_scenes"] = [SCENE, "hand2"]
    _write(hand, "skew-both", WITHOUT_RSU, provenance, scenes=(SCENE, "hand2"))
    with pytest.raises(ContributionError, match="fused output there is not the run's ego's"):
        _report(hand, ["skew-both"], clean="skew")
    _write(hand, "skew-without-rsu", WITHOUT_RSU, _provenance(drop_spec("rsu")))
    rsu = _agents(_report(hand, ["skew-without-rsu"], clean="skew"))["rsu"]
    assert rsu["scenes_not_run"] == [{"scene_id": "hand2", "reason": "model ego"}]
    assert rsu["measure"] == -1.0


def test_dropping_an_agent_is_part_of_the_scene_cache_key(tmp_path: Path) -> None:
    scenes = tmp_path / "scenes"
    write_scene(replace(cooperative_scene(), scene_id="coop"), scenes / "coop")
    env = {"PATH": os.environ.get("PATH", "/usr/bin"), "HOME": str(tmp_path)}

    def hits(spec: PerturbationSpec | None, *, force: bool = True) -> int:
        options = RunOptions(perturbation=spec, force=force)
        manifest = load_manifest(FAKE)
        out = tmp_path / "out"
        report = run_batch(
            manifest, scenes, out, "r1", options, created_utc="2026-12-22T00:00:00Z", parent_env=env
        )
        return report.cache_hits

    assert hits(None, force=False) == 0
    assert hits(drop_spec("uav")) == 0  # not the clean run's entry
    assert hits(drop_spec("uav")) == 1  # its own entry
    assert hits(drop_spec("mast")) == 0  # not the entry of the run without uav


# --- the plan, end to end with the fake plugin ---------------------------------------------


def _reordered(scene_id: str) -> Scene:
    scene = cooperative_scene()
    vehicle, uav, mast = scene.agents
    return replace(scene, scene_id=scene_id, agents=(uav, vehicle, mast))


def _fake_clean(root: Path, *scenes: Scene, manifest: Path = FAKE) -> Path:
    for scene in scenes:
        write_scene(scene, root / scene.scene_id)
    argv = ["model", "run", "--manifest", str(manifest), "--scenes", str(root)]
    main([*argv, "--out", str(root / "predictions"), "--run-id", "clean", "--evaluate"])
    return root / "predictions"


CAMERA_NOTE = (
    "the model reads camera images: add the clean run's --media-root options, if any; an "
    "image that cannot be found is left out of the frame"
)


def test_the_plan_drops_exactly_one_agent_per_run_never_the_ego_and_its_commands_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "scenes"
    coop = replace(cooperative_scene(), scene_id="coop")
    predictions = _fake_clean(root, coop, _reordered("coop2"))
    plan = plan_runs(root, predictions, "clean", manifest_file=FAKE)
    assert [(s.scene_id, s.ego, s.dropped) for s in plan.scenes] == [
        ("coop", "vehicle", ("uav", "mast")),
        ("coop2", "uav", ("vehicle", "mast")),
    ]
    assert [(r.agent_id, r.run_id, r.scene_ids) for r in plan.runs] == [
        ("mast", "clean-without-mast", ("coop", "coop2")),
        ("uav", "clean-without-uav", ("coop",)),
        ("vehicle", "clean-without-vehicle", ("coop2",)),
    ]
    for run in plan.runs:
        command = list(run.command)
        assert command[:4] == ["coperceive", "model", "run", f"--manifest={FAKE}"]
        assert command[4] == "--model=default"
        assert f"--perturb={drop_spec(run.agent_id).canonical()}" in command
        assert f"--scene-ids={','.join(run.scene_ids)}" in command
        assert "--evaluate" in command and not any(item.startswith("--option") for item in command)
        assert not any(item.startswith("--source") for item in command)
    assert plan.notes == (CAMERA_NOTE,)
    text = render_plan(plan)
    assert "# scene 'coop2': ego 'uav' kept; left out in turn: 'vehicle', 'mast'" in text
    assert f"# note (not in run.json): {CAMERA_NOTE}" in text
    assert shlex.join(plan.runs[0].command) in text
    assert text.endswith(shlex.join(plan.report) + "\n")

    for run in plan.runs:
        main(shlex.split(shlex.join(run.command))[1:])
        meta = json.loads((predictions / run.run_id / "run.json").read_text(encoding="utf-8"))
        assert dropped_agent(meta["provenance"]["perturbation"]) == run.agent_id
        egos = {scene.scene_id: scene.ego for scene in plan.scenes}
        for scene_id in run.scene_ids:
            frames = json.loads(
                (predictions / run.run_id / "perturbed" / scene_id / "frames.json").read_text(
                    encoding="utf-8"
                )
            )
            assert frames["ego_agent_id"] == egos[scene_id] != run.agent_id
            for frame in frames["frames"]:
                present = {item["agent_id"]: item["present"] for item in frame["agents"]}
                assert present.get(run.agent_id) in (None, False)
                assert present[egos[scene_id]] is True
                assert sum(not value for value in present.values()) <= 1
    monkeypatch.chdir(tmp_path)
    main(list(plan.report[1:]))
    document = json.loads((tmp_path / "contribution.json").read_text(encoding="utf-8"))
    assert check_document(document) == []
    agents = _agents(document)
    # The fake model's box for an agent depends on that agent's pose alone, so leaving one
    # agent out changes no other agent's boxes: N = 0 everywhere. The ego's result is its
    # own output (the fake model writes no fused one). |F| counts the ego's pose times at
    # which the agent has a pose too: mast at 0 in coop only, uav at 100 and 200 ms in coop,
    # the vehicle at 100 and 200 ms in coop2 (the uav is the ego there).
    expected: dict[str, tuple[list[dict[str, str]], int]] = {
        "mast": ([], 1),
        "uav": ([{"scene_id": "coop2", "reason": "ego"}], 2),
        "vehicle": ([{"scene_id": "coop", "reason": "ego"}], 2),
    }
    for agent_id, (not_run, frames_with_agent) in expected.items():
        agent = agents[agent_id]
        assert agent["scenes_not_run"] == not_run
        terms = (agent["frames_with_agent"], agent["net_detections"], agent["measure"])
        assert terms == (frames_with_agent, 0, 0.0)
        counts = cast(dict[str, int], agent["counts"])
        assert counts["kept"] > 0 and counts["moved"] == counts["lost"] == counts["gained"] == 0
        for scene in map(_d, _l(agent["scenes"])):
            outputs = [_d(item) for item in _l(scene["outputs"])]
            assert outputs and agent_id not in [item["agent_id"] for item in outputs]
            for item in outputs:
                assert item["ego_result"] is (item["agent_id"] == scene["ego"])
    assert (tmp_path / "contribution.csv").read_text(encoding="utf-8") == csv_text(document)
    capsys.readouterr()


EGO_RULE = {"option": "ego_agent", "first_of_type": "vehicle"}


def test_the_plan_keeps_the_models_own_ego_on_a_scene_that_lists_a_roadside_unit_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The model's manifest states its ego rule (inputs.ego: the agent --option ego_agent
    # names, else the first vehicle), as the OpenCOOD models do. The scene lists its roadside
    # unit first, so the first agent the run includes is not the model's ego: the plan keeps
    # the first vehicle, car-a, and leaves the roadside unit out in turn like car-b.
    manifest = fake_manifest(tmp_path, {"frame_inputs": ["poses", "points"], "ego": EGO_RULE})
    root = tmp_path / "scenes"
    predictions = _fake_clean(root, rsu_first_scene(), manifest=manifest)
    plan = plan_runs(root, predictions, "clean", manifest_file=manifest)
    assert [(s.scene_id, s.ego, s.dropped) for s in plan.scenes] == [
        (SCENE_ID, "car-a", ("rsu", "car-b")),
    ]
    assert [(run.agent_id, run.scene_ids) for run in plan.runs] == [
        ("car-b", (SCENE_ID,)),
        ("rsu", (SCENE_ID,)),
    ]
    line = f"# scene '{SCENE_ID}': ego 'car-a' kept; left out in turn: 'rsu', 'car-b'"
    assert line in render_plan(plan)
    # The printed commands run, and each run kept car-a as the ego.
    for run in plan.runs:
        main(shlex.split(shlex.join(run.command))[1:])
        path = predictions / run.run_id / "perturbed" / SCENE_ID / "frames.json"
        frames = json.loads(path.read_text(encoding="utf-8"))
        assert frames["ego_agent_id"] == "car-a"
        for frame in frames["frames"]:
            present = {item["agent_id"]: item["present"] for item in frame["agents"]}
            assert present == {name: name != run.agent_id for name in ("rsu", "car-a", "car-b")}
    monkeypatch.chdir(tmp_path)
    main(list(plan.report[1:]))
    document = json.loads((tmp_path / "contribution.json").read_text(encoding="utf-8"))
    assert check_document(document) == []
    agents = _agents(document)
    assert sorted(agents) == ["car-b", "rsu"]
    for agent in agents.values():
        assert agent["scenes_not_run"] == []
        assert [_d(scene)["ego"] for scene in _l(agent["scenes"])] == ["car-a"]

    # The rule reads the clean run's recorded options: an ego named by --option is kept.
    argv = ["model", "run", "--manifest", str(manifest), "--scenes", str(root)]
    argv += ["--out", str(predictions), "--evaluate"]
    main([*argv, "--run-id", "pinned", "--option", "ego_agent=car-b"])
    pinned = plan_runs(root, predictions, "pinned", manifest_file=manifest)
    assert [(s.ego, s.dropped) for s in pinned.scenes] == [("car-b", ("rsu", "car-a"))]
    assert all("--option=ego_agent=car-b" in run.command for run in pinned.runs)
    # The rule's refusal, in its own words: the option names an agent the scene does not have.
    main([*argv, "--run-id", "named", "--option", "ego_agent=truck"])
    with pytest.raises(ContributionError, match="--option ego_agent=truck names the ego, but"):
        plan_runs(root, predictions, "named", manifest_file=manifest)
    capsys.readouterr()


def test_the_plan_carries_the_clean_runs_source(tmp_path: Path) -> None:
    # A copy of the fake plugin whose model declares a second source first: the clean run
    # was made with --source single, which run.json does not record but its outputs show.
    plugin = tmp_path / "plugin"
    shutil.copytree(FAKE.parent, plugin, ignore=shutil.ignore_patterns("__pycache__"))
    manifest = plugin / FAKE.name
    text = manifest.read_text(encoding="utf-8")
    two = text.replace("        single: fake\n", "        first: unused\n        single: fake\n")
    assert two != text
    manifest.write_text(two, encoding="utf-8")
    root = tmp_path / "scenes"
    for scene in (replace(cooperative_scene(), scene_id="coop"),):
        write_scene(scene, root / scene.scene_id)
    argv = ["model", "run", "--manifest", str(manifest), "--scenes", str(root), "--source=single"]
    main([*argv, "--out", str(root / "predictions"), "--run-id", "clean", "--evaluate"])
    plan = plan_runs(root, root / "predictions", "clean", manifest_file=manifest)
    assert plan.runs and all("--source=single" in run.command for run in plan.runs)
    assert plan.notes == (CAMERA_NOTE,)


CHECKPOINT_MANIFEST = FAKE.with_name("model-checkpoint.yaml")


def _as_slurm_job(predictions: Path, run_id: str, job: str) -> str:
    """run.json of ``run_id`` as a `model run --slurm` job writes it: the declared checkpoint
    option and the checkpoint's path name the copy staged into that job's scratch."""
    staged = f"/scratch-a/job-{job}/checkpoints/checkpoint/weights.pth"
    path = predictions / run_id / "run.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    provenance = document["provenance"]
    provenance["options"]["checkpoint"] = staged
    provenance["checkpoint"]["path"] = staged
    provenance["slurm_job_id"] = job
    path.write_text(json.dumps(document), encoding="utf-8")
    return staged


def test_runs_with_a_staged_checkpoint_form_a_set_and_the_plan_copies_no_scratch_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # A model that declares its checkpoint option (as every OpenCOOD zoo entry does). The
    # clean run is made locally, then its run.json is made what a Slurm job records.
    weights = tmp_path / "my weights.pth"
    weights.write_bytes(b"synthetic weights")
    root = tmp_path / "scenes"
    write_scene(replace(cooperative_scene(), scene_id="coop"), root / "coop")
    predictions = root / "predictions"
    argv = ["model", "run", "--manifest", str(CHECKPOINT_MANIFEST), "--scenes", str(root)]
    argv += ["--out", str(predictions), "--run-id", "clean", "--evaluate"]
    main([*argv, f"--option=checkpoint={weights}"])
    meta = json.loads((predictions / "clean" / "run.json").read_text(encoding="utf-8"))
    md5 = str(meta["provenance"]["checkpoint"]["md5"])
    flag = f"--option=checkpoint={weights.resolve()}"

    def plan(checkpoint: Path | None = None) -> Plan:
        return plan_runs(
            root, predictions, "clean", manifest_file=CHECKPOINT_MANIFEST, checkpoint=checkpoint
        )

    # A local clean run: its recorded checkpoint path is the file, and the plan copies it,
    # but not once the file there holds other bytes.
    assert all(flag in run.command for run in plan().runs)
    weights.write_bytes(b"retrained weights, another size")
    assert not any(flag in run.command for run in plan().runs)
    weights.write_bytes(b"synthetic weights")
    staged = _as_slurm_job(predictions, "clean", "7")
    unfilled = plan()
    text = render_plan(unfilled)
    assert staged not in text and "job-7" not in text
    commands = [item for run in unfilled.runs for item in run.command]
    assert not any(item.startswith("--option=checkpoint") for item in commands)
    (note,) = [note for note in unfilled.notes if "--checkpoint FILE" in note]
    assert f"with the recorded MD5 ({md5};" in note
    assert f"# note (not in run.json): {note}" in text
    # With --checkpoint the commands are complete again: the file's MD5 is the recorded one.
    planned = plan(weights)
    assert planned.notes == (CAMERA_NOTE,)
    assert all(flag in run.command for run in planned.runs)
    capsys.readouterr()
    cli = ["eval", "contribution", "plan", "clean", "--root", str(root)]
    main([*cli, "--manifest", str(CHECKPOINT_MANIFEST), "--checkpoint", str(weights)])
    assert capsys.readouterr().out == render_plan(planned)
    other = tmp_path / "other.pth"
    other.write_bytes(b"other weights")
    with pytest.raises(ContributionError, match="is not the checkpoint run 'clean' was made with"):
        plan(other)
    with pytest.raises(ContributionError, match="cannot be read"):
        plan(tmp_path / "missing.pth")

    # The runs the plan prints, one of them made a Slurm job of its own (another scratch
    # path), form a set with the clean run: the checkpoint is compared by its MD5.
    for run in planned.runs:
        main(shlex.split(shlex.join(run.command))[1:])
    _as_slurm_job(predictions, planned.runs[0].run_id, "8")
    monkeypatch.chdir(tmp_path)
    main(list(planned.report[1:]))
    document = json.loads((tmp_path / "contribution.json").read_text(encoding="utf-8"))
    assert check_document(document) == []
    assert sorted(_agents(document)) == sorted(run.agent_id for run in planned.runs)

    # Runs that really differ are still refused.
    runs = [run.run_id for run in planned.runs]
    last = predictions / runs[-1] / "run.json"
    saved = last.read_text(encoding="utf-8")

    def refused(message: str, **changes: object) -> None:
        _edit_run(root, runs[-1], **changes)
        with pytest.raises(ContributionError, match=message):
            contribution_report(root, predictions, "clean", runs, manifest_file=CHECKPOINT_MANIFEST)
        last.write_text(saved, encoding="utf-8")

    recorded = cast(dict[str, object], json.loads(saved)["provenance"])
    options = cast(dict[str, object], recorded["options"])
    checkpoint = cast(dict[str, object], recorded["checkpoint"])
    refused("their checkpoint md5 differs", checkpoint={**checkpoint, "md5": "0" * 32})
    refused("their options differs", options={**options, "extra": True})
    refused("their model differs", model="known-answer")
    # Without a recorded MD5 the checkpoint paths are all there is, and they differ.
    refused("their options differs", checkpoint={**checkpoint, "md5": None})
    capsys.readouterr()


def _odd(scene: Scene, scene_id: str, names: dict[str, str]) -> Scene:
    """``scene`` with other agent ids and scene id; annotations follow their agents."""
    agents = tuple(replace(agent, agent_id=names[agent.agent_id]) for agent in scene.agents)
    notes = tuple(replace(item, agent_id=names[item.agent_id]) for item in scene.annotations)
    objects = shared_objects(notes)
    return replace(scene, scene_id=scene_id, agents=agents, annotations=notes, objects=objects)


def test_planned_commands_keep_odd_ids_and_paths_whole_through_a_shell_and_argparse(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    names = {"ego": "ego", "car-b": '-1 "q" $x', "rsu": "`b` \u00fc 'r'"}
    root = tmp_path / "my scenes"
    predictions = _fake_clean(root, _odd(_scene(), "-odd scene", names))
    plan = plan_runs(root, predictions, "clean", manifest_file=FAKE)
    assert [run.agent_id for run in plan.runs] == sorted(names.values())[:2]
    for run in plan.runs:
        assert shlex.split(shlex.join(run.command)) == list(run.command)
        args = build_parser("model").parse_args(list(run.command[1:]))
        assert load_perturbation(args.perturb) == drop_spec(run.agent_id)
        assert (args.run_id, args.scene_ids, args.manifest) == (run.run_id, "-odd scene", str(FAKE))
        assert (args.scenes, args.out) == (str(root), str(predictions))
    commands = [list(run.command) for run in plan.runs] + [list(plan.report)]
    for line in render_plan(plan).splitlines():
        assert line.startswith("# ") or shlex.split(line) in commands
    args = build_parser("eval").parse_args(list(plan.report[1:]))
    assert (args.run_id, args.runs) == ("clean", [run.run_id for run in plan.runs])
    assert (args.root, args.manifest) == (str(root), str(FAKE))
    capsys.readouterr()


def test_the_plan_refuses_runs_it_cannot_plan_for(
    tmp_path: Path, hand: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    predictions = hand / "predictions"
    with pytest.raises(ContributionError, match="was made with a fault spec"):
        plan_runs(hand, predictions, "clean-without-rsu", manifest_file=FAKE)
    _write(hand, "imported", CLEAN, None)
    with pytest.raises(ContributionError, match="records no model"):
        plan_runs(hand, predictions, "imported", manifest_file=FAKE)
    with pytest.raises(ContributionError, match="declares no checkpoint option"):
        plan_runs(hand, predictions, "clean", manifest_file=FAKE, checkpoint=tmp_path / "w.pth")

    root = tmp_path / "fake"
    fake = _fake_clean(root, replace(cooperative_scene(), scene_id="coop"))
    # Scored again under the legacy protocol: the plan finds the protocol that gives the
    # clean run's config. A config file of its own must be named.
    main(["eval", "run", "clean", "--root", str(root), "--protocol", "legacy"])
    assert "--protocol=legacy" in plan_runs(root, fake, "clean", manifest_file=FAKE).runs[0].command
    config = tmp_path / "centre.yaml"
    config.write_text("criterion: centre\nthresholds: [2.0, 1.0]\ndisplay_threshold: 2.0\n")
    main(["eval", "run", "clean", "--root", str(root), "--config", str(config)])
    with pytest.raises(ContributionError, match="cannot be scored as run 'clean' was"):
        plan_runs(root, fake, "clean", manifest_file=FAKE)
    planned = plan_runs(root, fake, "clean", manifest_file=FAKE, eval_config=config)
    assert f"--eval-config={config}" in planned.runs[0].command
    main(["eval", "run", "clean", "--root", str(root)])
    assert plan_runs(root, fake, "clean", manifest_file=FAKE).runs
    shutil.copytree(root / "coop", root / "co,op")
    shutil.copytree(fake / "clean" / "coop", fake / "clean" / "co,op")
    with pytest.raises(ContributionError, match="has a comma in its id"):
        plan_runs(root, fake, "clean", manifest_file=FAKE)
    _edit_run(root, "clean", manifest_sha256="f" * 64)
    with pytest.raises(ContributionError, match="is not the one run 'clean' was made with"):
        plan_runs(root, fake, "clean", manifest_file=FAKE)

    scene = cooperative_scene()
    alone = tuple(item for item in scene.annotations if item.agent_id == "vehicle")
    solo = replace(
        scene,
        scene_id="solo",
        agents=scene.agents[:1],
        sensors=tuple(s for s in scene.sensors if s.agent_id == "vehicle"),
        annotations=alone,
        objects=shared_objects(alone),
    )
    single = _fake_clean(tmp_path / "solo", solo)
    with pytest.raises(ContributionError, match="has an agent besides its ego"):
        plan_runs(tmp_path / "solo", single, "clean", manifest_file=FAKE)
    with pytest.raises(SystemExit) as stopped:
        main(
            ["eval", "contribution", "plan", "clean", "--root", str(tmp_path / "solo")]
            + ["--manifest", str(FAKE)]
        )
    assert stopped.value.code == 1 and "besides its ego" in capsys.readouterr().err


def test_a_coperceive_error_is_what_the_cli_reports() -> None:
    assert issubclass(ContributionError, CoperceiveError)
