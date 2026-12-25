# SPDX-License-Identifier: Apache-2.0
"""The dataset check engine in Python: progress events, findings, ``--progress-json``.

Scenes are synthetic and built here, as in ``tests/test_validate.py``: a clean scene, a
gap, a pose jump, two agents whose clocks never meet, and a scene with a table removed.
The report has no sensor-level check, so there is no "missing sensor" finding to expect;
the nearest thing it reports is a scene that cannot be read.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from coperceive.cli import main
from coperceive.model import (
    SCHEMA_VERSION,
    Agent,
    AgentType,
    Clock,
    Modality,
    Scene,
    Sensor,
    StampedPose,
)
from coperceive.progress_json import PROGRESS_SCHEMA, ProgressStream
from coperceive.se3 import SE3
from coperceive.store import write_scene
from coperceive.validate import (
    CHECK_NAMES,
    FINDINGS_SCHEMA,
    findings,
    findings_document,
    validate_root,
    write_report,
)

# The same lines the Rust test of the app's command reads (src-tauri/src/scene_check.rs).
FIXTURE = Path(__file__).parent / "fixtures" / "scene_check" / "pose_jump.ndjson"
# The documents the Library's result view is tested with (web/src/desktop/sceneCheckView.test.ts).
T1_DOCUMENTS = Path(__file__).parent / "fixtures" / "scene_check" / "t1_documents.json"
HEARTBEATS = {"loading", "working"}


def _agent(agent_id: str, kind: AgentType, samples: list[tuple[int, float]], z: float) -> Agent:
    poses = tuple(
        StampedPose(time_us, SE3.identity().translation(x, 0.0, z)) for time_us, x in samples
    )
    return Agent(agent_id, kind, poses, ())


def _vehicle(samples: list[tuple[int, float]]) -> Agent:
    return _agent("vehicle", AgentType.VEHICLE, samples, 0.0)


def _write(directory: Path, scene_id: str, *agents: Agent) -> None:
    scene = Scene(
        schema_version=SCHEMA_VERSION,
        scene_id=scene_id,
        world_frame="ENU",
        clock=Clock("us", "check fixture"),
        agents=agents,
        sensors=(),
        annotations=(),
        objects=(),
    )
    write_scene(scene, directory)


CLEAN = [(0, 0.0), (100_000, 1.0), (200_000, 2.0), (300_000, 3.0)]
# A 0.2 s step among 0.1 s steps: one missing frame, at an even 10 m/s.
GAP = [(0, 0.0), (100_000, 1.0), (200_000, 2.0), (400_000, 4.0)]
# One step of 100 m in 0.1 s: 1000 m/s, and the accelerations that go with it.
JUMP = [(0, 0.0), (100_000, 0.0), (200_000, 100.0)]
# The same jump, then a 0.2 s gap: one missing frame and five pose warnings.
MIXED = [(0, 0.0), (100_000, 0.0), (200_000, 100.0), (400_000, 100.0)]


def _write_clock(directory: Path) -> None:
    """A vehicle and a UAV sampled 50 ms apart: no pose of one at the other's times."""
    vehicle = _vehicle(CLEAN[:3])
    uav = _agent("uav", AgentType.UAV, [(50_000, 0.0), (150_000, 1.0), (250_000, 2.0)], 25.0)
    _write(directory, "clock", vehicle, uav)


def _write_broken(directory: Path) -> None:
    _write(directory, "broken", _vehicle(CLEAN))
    (directory / "images.parquet").unlink()


def _plain(value: object) -> Any:
    """``value`` as untyped JSON data, for indexing in assertions."""
    return value


def _mixed_root(tmp_path: Path) -> Path:
    root = tmp_path / "scenes"
    _write_clock(root / "a-clock")
    _write(root / "b-mixed", "mixed", _vehicle(MIXED))
    _write(root / "c-clean", "clean", _vehicle(CLEAN))
    _write_broken(root / "d-broken")
    return root


def test_the_report_is_the_same_with_and_without_a_progress_callback(tmp_path: Path) -> None:
    root = _mixed_root(tmp_path)
    events: list[Mapping[str, object]] = []
    plain = validate_root(root)
    watched = validate_root(root, progress=events.append)
    assert events
    assert json.dumps(watched, indent=2) == json.dumps(plain, indent=2)
    write_report(plain, tmp_path / "plain.json", tmp_path / "plain.md")
    write_report(watched, tmp_path / "watched.json", tmp_path / "watched.md")
    assert (tmp_path / "watched.json").read_bytes() == (tmp_path / "plain.json").read_bytes()
    assert (tmp_path / "watched.md").read_bytes() == (tmp_path / "plain.md").read_bytes()


def test_progress_names_each_scene_and_each_of_the_six_checks_in_order(tmp_path: Path) -> None:
    root = tmp_path / "scenes"
    _write(root / "a-clean", "clean", _vehicle(CLEAN))
    _write_broken(root / "b-broken")
    events: list[Mapping[str, object]] = []
    validate_root(root, progress=events.append)
    assert len(CHECK_NAMES) == 6
    assert [dict(event) for event in events] == [
        {"event": "scenes", "total": 2},
        # Progress names the folder ("a-clean"), not the manifest's scene id ("clean").
        {"event": "reading", "folder": "a-clean", "done": 0, "total": 2},
        *[
            {"event": "check", "folder": "a-clean", "check": name, "index": index, "total": 6}
            for index, name in enumerate(CHECK_NAMES, start=1)
        ],
        {"event": "scene", "folder": "a-clean", "done": 1, "total": 2},
        # A scene that cannot be read has no checks; it still counts as done.
        {"event": "reading", "folder": "b-broken", "done": 1, "total": 2},
        {"event": "scene", "folder": "b-broken", "done": 2, "total": 2},
    ]
    assert all("scene_id" not in event for event in events)


def test_findings_keep_scene_order_then_check_order(tmp_path: Path) -> None:
    report = validate_root(_mixed_root(tmp_path))
    rows = findings(report)
    assert [(row["scene_id"], row["check"], row["kind"]) for row in rows] == [
        ("clock", "cross_sync", "cross_agent_sync_miss"),
        ("mixed", "time_sync", "missing_frames"),
        # Pose warnings in the report's order: largest value first.
        ("mixed", "pose", "acceleration"),
        ("mixed", "pose", "acceleration"),
        ("mixed", "pose", "smoothed_acceleration"),
        ("mixed", "pose", "smoothed_acceleration"),
        ("mixed", "pose", "speed"),
        ("d-broken", "read", "unreadable_scene"),
    ]
    # Levels are the report's own words: its hard failures, and each warning's severity.
    assert [row["level"] for row in rows] == [
        "hard_failure",
        "hard_failure",
        *["warning"] * 5,
        "hard_failure",
    ]
    assert _plain(report)["aggregate"]["hard_failure_count"] == 3
    assert [row["time_us"] for row in rows if row["check"] == "pose"] == [
        200_000,
        400_000,
        200_000,
        400_000,
        200_000,
    ]


def test_hard_failures_carry_an_agent_or_a_time_only_where_the_report_has_one(
    tmp_path: Path,
) -> None:
    report = validate_root(_mixed_root(tmp_path))
    rows = findings(report)
    assert rows[0] == {
        "check": "cross_sync",
        "level": "hard_failure",
        "kind": "cross_agent_sync_miss",
        "scene_id": "clock",
        "message": "Agent uav has no pose at 3 of agent vehicle's sample times (tolerance 0 µs).",
        "agent_id": "uav",
    }
    # A gap is counted per agent in the report, with no time: nothing to go to.
    assert rows[1] == {
        "check": "time_sync",
        "level": "hard_failure",
        "kind": "missing_frames",
        "scene_id": "mixed",
        "message": "Missing frames: 1 (vehicle 1).",
    }
    # A removed table (the nearest thing to missing sensor data) is an unreadable scene.
    # Its message repeats the read error's text, on one line. That text is the only place
    # where a finding can hold a path.
    broken = rows[-1]
    assert set(broken) == {"check", "level", "kind", "scene_id", "message"}
    error = _plain(report)["scenes"][-1]["error"]
    assert broken["message"] == "The scene could not be read: " + " ".join(error.split())
    assert all(str(tmp_path) not in json.dumps(row) for row in rows[:-1])


def test_a_pose_jump_gives_findings_with_agent_and_time(tmp_path: Path) -> None:
    _write(tmp_path / "jump", "jump", _vehicle(JUMP))
    report = validate_root(tmp_path / "jump")
    shared = {"check": "pose", "level": "warning", "scene_id": "jump"}
    where = {"agent_id": "vehicle", "time_us": 200_000}
    sharp = "Acceleration of 10000.0 m/s² is above the limit of 20.0 m/s²."
    smoothed = "Acceleration smoothed over 0.5 s is 5000.0 m/s², above the limit of 20.0 m/s²."
    fast = "Speed of 1000.0 m/s is above the limit of 40.0 m/s."
    assert findings(report) == [
        {**shared, "kind": "acceleration", "message": sharp, **where},
        {**shared, "kind": "smoothed_acceleration", "message": smoothed, **where},
        {**shared, "kind": "speed", "message": fast, **where},
    ]


def test_a_clean_scene_has_no_findings(tmp_path: Path) -> None:
    _write(tmp_path / "clean", "clean", _vehicle(CLEAN))
    report = validate_root(tmp_path / "clean")
    assert findings(report) == []
    assert findings_document(report) == {
        "schema": FINDINGS_SCHEMA,
        "checks": list(CHECK_NAMES),
        "summary": {
            "scenes_read": 1,
            "scenes_failed": 0,
            "missing_frames": 0,
            "warning_count": 0,
            "warnings_listed": 0,
            "hard_failure_count": 0,
        },
        "findings": [],
    }


def test_the_document_says_how_many_warnings_the_report_lists(tmp_path: Path) -> None:
    # 30 steps of 100 m back and forth: 30 speed warnings, and the report lists 20.
    zigzag = [(index * 100_000, 100.0 * (index % 2)) for index in range(31)]
    _write(tmp_path / "zigzag", "zigzag", _vehicle(zigzag))
    document = _plain(findings_document(validate_root(tmp_path / "zigzag")))
    assert document["summary"]["warning_count"] == 30
    assert document["summary"]["warnings_listed"] == 20
    assert len(document["findings"]) == 20


def test_findings_spell_an_infinite_value_and_read_an_odd_report_leniently() -> None:
    # Two samples with one time give an infinite speed. A later report may add a kind: its
    # row has no severity here, so it takes the name of the list it stands in, and its
    # message holds only the row's own kind, value and threshold.
    timed = {"agent_id": "a", "time_us": 5, "kind": "speed", "severity": "warning"}
    warnings = [
        {**timed, "value": float("inf"), "threshold": 40.0},
        {"kind": "jerk", "value": 3.0, "threshold": 1.0},
    ]
    report: dict[str, object] = {"scenes": [{"scene_id": "s", "pose": {"warnings": warnings}}]}
    rows = findings(report)
    assert rows[0]["message"] == "Speed of infinite m/s is above the limit of 40.0 m/s."
    assert (rows[0]["agent_id"], rows[0]["time_us"]) == ("a", 5)
    expected = {"check": "pose", "level": "warning", "kind": "jerk", "scene_id": "s"}
    assert rows[1] == {**expected, "message": "jerk: value 3.0, threshold 1.0."}
    # The result line stays strict JSON even where the report file is not.
    json.dumps(findings_document(report), allow_nan=False)
    assert findings({}) == []


def test_the_heartbeat_takes_the_event_name_it_is_given(capsys: pytest.CaptureFixture[str]) -> None:
    ticks: list[float] = []

    def clock() -> float:
        ticks.append(float(len(ticks)))  # the stream starts at 0; each beat reads once
        return ticks[-1]

    stream = ProgressStream(interval_s=0.01, clock=clock)
    pause = threading.Event()
    with stream.loading("working"):
        for _ in range(1000):  # at most about 10 s, normally a few hundredths
            if len(ticks) >= 2:
                break
            pause.wait(0.01)
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert lines
    assert lines[0] == {"schema": PROGRESS_SCHEMA, "event": "working", "elapsed_s": 1.0}
    assert {line["event"] for line in lines} == {"working"}


def _events(out: str) -> list[dict[str, Any]]:
    """Every stdout line as a progress event, without the timed heartbeat lines."""
    events: list[dict[str, Any]] = []
    for line in out.splitlines():
        event = json.loads(line)
        assert event["schema"] == PROGRESS_SCHEMA, line
        if event["event"] not in HEARTBEATS:
            events.append(event)
    return events


def test_progress_json_replaces_the_plain_lines_and_leaves_the_files_alone(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write(tmp_path / "jump", "jump", _vehicle(JUMP))
    monkeypatch.chdir(tmp_path)
    main(["validate", "jump", "--json", "plain.json", "--markdown", "plain.md"])
    assert capsys.readouterr().out.splitlines() == [
        "wrote plain.json",
        "wrote plain.md",
        "scenes 1 failed 0 missing_frames 0 warnings 3 hard 0",
    ]
    outputs = ["--json", "report.json", "--markdown", "report.md"]
    main(["validate", "jump", "--progress-json", *outputs])
    events = _events(capsys.readouterr().out)
    assert [event["event"] for event in events] == [
        "started",
        "scenes",
        "reading",
        *["check"] * 6,
        "scene",
        "written",
        "result",
    ]
    assert events[-2] == {
        "schema": PROGRESS_SCHEMA,
        "event": "written",
        "json": "report.json",
        "markdown": "report.md",
    }
    assert Path("report.json").read_bytes() == Path("plain.json").read_bytes()
    assert Path("report.md").read_bytes() == Path("plain.md").read_bytes()
    # One function builds the findings of the CLI's last line and of the report file.
    report = json.loads(Path("report.json").read_text(encoding="utf-8"))
    assert events[-1]["document"] == findings_document(report)
    # The app's side of the same lines: the Rust test reads this file.
    expected = [json.loads(line) for line in FIXTURE.read_text(encoding="utf-8").splitlines()]
    assert events == expected


def test_strict_and_a_missing_folder_keep_their_exit_codes_with_progress_json(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write(tmp_path / "gap", "gap", _vehicle(GAP))
    argv = ["validate", str(tmp_path / "gap"), "--progress-json", "--strict"]
    outputs = ["--json", str(tmp_path / "gap.json"), "--markdown", str(tmp_path / "gap.md")]
    with pytest.raises(SystemExit) as strict:
        main([*argv, *outputs])
    assert strict.value.code == 1
    last = _events(capsys.readouterr().out)[-1]
    assert last["event"] == "result"
    assert last["document"]["summary"]["hard_failure_count"] == 1
    assert (tmp_path / "gap.json").is_file()

    with pytest.raises(SystemExit) as missing:
        main(["validate", str(tmp_path / "nowhere"), "--progress-json", *outputs])
    assert missing.value.code == 2
    captured = capsys.readouterr()
    assert [event["event"] for event in _events(captured.out)] == ["started"]
    assert "not a directory" in captured.err


def _write_t1(directory: Path, name: str) -> None:
    """Five synthetic scenes: a clean one, a planted gap, a pose jump, a camera without a
    single image ("missing sensor") and a scene the reader refuses. The report has no
    sensor check, so the missing sensor gives no finding."""
    if name == "clean":
        _write(directory, name, _vehicle(CLEAN))
    elif name == "gap":
        _write(directory, name, _vehicle(GAP))
    elif name == "pose_jump":
        _write(directory, name, _vehicle(JUMP))
    elif name == "missing_sensor":
        camera = Sensor(
            "front",
            "vehicle",
            Modality.CAMERA,
            SE3.identity(),
            1920,
            1080,
            1000.0,
            1000.0,
            960.0,
            540.0,
        )
        scene = Scene(
            schema_version=SCHEMA_VERSION,
            scene_id=name,
            world_frame="ENU",
            clock=Clock("us", "check fixture"),
            agents=(_vehicle(CLEAN),),
            sensors=(camera,),
            annotations=(),
            objects=(),
        )
        write_scene(scene, directory)
    else:
        # A schema the reader does not know: an unreadable scene whose message holds no path.
        _write(directory, name, _vehicle(CLEAN))
        manifest = directory / "manifest.json"
        loaded = json.loads(manifest.read_text(encoding="utf-8"))
        loaded["schema_version"] = 99
        manifest.write_text(json.dumps(loaded), encoding="utf-8")


def test_each_scene_check_fixture_is_what_the_cli_prints(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    expected = json.loads(T1_DOCUMENTS.read_text(encoding="utf-8"))
    names = ["clean", "gap", "pose_jump", "missing_sensor", "unreadable"]
    assert sorted(names) == sorted(key for key in expected if not key.startswith("_"))
    for name in names:
        scene = tmp_path / name
        _write_t1(scene, name)
        reports = tmp_path / f"{name}-reports"
        reports.mkdir()
        outputs = ["--json", str(reports / "r.json"), "--markdown", str(reports / "r.md")]
        main(["validate", str(scene), "--progress-json", *outputs])
        last = _events(capsys.readouterr().out)[-1]
        assert last["event"] == "result", name
        assert last["document"] == expected[name], name
    # The pose jump is the scene of the lines the app's Rust test replays, under another id.
    shared = json.loads(FIXTURE.read_text(encoding="utf-8").splitlines()[-1])["document"]
    renamed = [{**row, "scene_id": "pose_jump"} for row in shared["findings"]]
    assert expected["pose_jump"] == {**shared, "findings": renamed}
