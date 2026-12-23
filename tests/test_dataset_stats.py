# SPDX-License-Identifier: Apache-2.0
"""``coperceive dataset stats``: the statistics document of a folder of scenes.

Every root here is synthetic and written with ``write_scene``. The numbers the
tests expect are worked out by hand from the poses and boxes in
``tests/dataset_stats_fixture.py``.
"""

from __future__ import annotations

import copy
import json
import re
import socket
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
from coperceive.cli import build_parser, main
from coperceive.dataset_stats import compute
from coperceive.dataset_stats.compute import dataset_stats, stats_target
from coperceive.dataset_stats.spec import (
    BY_NAME,
    DEFINITIONS,
    MEASURES,
    SIDECAR,
    DatasetStatsError,
    check_stats,
    dump_stats,
    schema_text,
    write_text,
)
from coperceive.demo import create
from coperceive.evaluation.schemautil import SchemaError, validate_schema
from coperceive.model import Agent, AgentType, BoxFrame, StampedPose
from coperceive.se3 import SE3
from coperceive.store import read_scene
from coperceive.validate import Thresholds, agreement, validate_root
from coperceive.viewdata import scene_directories

from tests.cooperative import cooperative_scene
from tests.dataset_stats_fixture import (
    agreeing_scene,
    bins,
    box,
    known_scene,
    measure,
    pose,
    scene,
    write_root,
)

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = ROOT / "docs" / "spec" / "dataset-stats.schema.json"
GUIDE = ROOT / "docs" / "guides" / "compare-datasets.md"


def test_a_root_with_known_boxes_gives_the_hand_computed_counts(tmp_path: Path) -> None:
    document = dataset_stats(write_root(tmp_path, known_scene()))
    assert document["format"] == "coperceive-dataset-stats"
    assert document["format_version"] == 1
    assert document["label"] == "unknown"  # write_scene records no adapter
    assert document["adapters"] == {"unknown": 1}
    # Samples are the distinct pose times: 0, 0.1 s and 0.2 s.
    assert document["totals"] == {"scenes": 1, "samples": 3, "agents": 2, "boxes": 5}
    assert document["scenes"] == [{"scene_id": "alpha", "samples": 3, "agents": 2, "boxes": 5}]
    assert document["unreadable"] == []
    assert document["agent_types"] == {"infrastructure": 1, "vehicle": 1}
    assert document["classes"] == {"car": 4, "pedestrian": 1}
    # One scene with two agents: the bin [2, 3).
    assert bins(document, "agents_per_scene") == [0, 0, 1, 0, 0, 0, 0, 0, 0]
    # Two agents have a pose at 0 and at 0.1 s, one at 0.2 s.
    assert bins(document, "agents_per_sample") == [0, 1, 2, 0, 0, 0, 0, 0, 0]
    # Car: 2, 1 and 0 boxes at its three times. Unit: 1, 0, and 1 at the time without a pose.
    assert bins(document, "boxes_per_agent_sample") == [0, 2, 3, 1, 0, 0, 0, 0, 0, 0]


def test_object_range_bins_follow_the_documented_edges(tmp_path: Path) -> None:
    document = dataset_stats(write_root(tmp_path, known_scene()))
    row = measure(document, "object_range_m")
    assert row["unit"] == "m"
    assert row["status"] == "measured" and row["reason"] is None
    assert row["left_out"] == 1  # the box at 0.3 s, when its agent has no pose
    assert row["histogram"] == {
        "edges": [0, 10, 20, 30, 40, 50, 60, 70, 80, 100, 120, 150, 200],
        # 5 m, then 10 m (a bin starts at its lower edge), then 25 m.
        "counts": [1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0],
        "below": 0,
        "above": 1,  # 250 m
    }
    assert row["summary"] == {
        "count": 4,
        "min": 5.0,
        "p05": 5.0,
        "median": 25.0,
        "p95": 250.0,
        "max": 250.0,
    }


def test_a_body_frame_box_is_ranged_in_the_world_plane(tmp_path: Path) -> None:
    # The agent is rolled 90 degrees, then turned 90 degrees, and lifted 30 m. Its box at
    # (6, 3, 8) in the body frame is rolled to (6, -8, 3) and turned to (8, 6, 3) in world
    # axes: 10 m away in the world x-y plane. The other readings give other numbers: 6.71 m
    # in the body's own x-y plane or with the roll ignored, 10.44 m in three dimensions,
    # 8.54 m with the rotation inverted.
    turned = SE3.from_rpy_deg(90.0, 0.0, 90.0).translation(100.0, 100.0, 30.0)
    agent = Agent("uav-a", AgentType.UAV, (StampedPose(0, turned),))
    boxes = (box("uav-a", 0, (6.0, 3.0, 8.0), frame=BoxFrame.BODY),)
    document = dataset_stats(write_root(tmp_path, scene("lifted", (agent,), boxes)))
    summary = measure(document, "object_range_m")["summary"]
    assert summary["count"] == 1
    assert summary["min"] == pytest.approx(10.0, abs=1e-9)


def test_box_sizes_are_binned_per_class(tmp_path: Path) -> None:
    document = dataset_stats(write_root(tmp_path, known_scene()))
    # Car lengths 4, 4.6, 4, 4: all in [4, 5), the seventh bin of the length edges.
    assert measure(document, "box_length_m", "car")["histogram"]["counts"][6] == 4
    assert measure(document, "box_length_m", "car")["summary"]["count"] == 4
    assert measure(document, "box_length_m", "car")["summary"]["max"] == 4.6
    # Width 2 is in [2, 2.5); height 1.5 is in [1.5, 2).
    assert bins(document, "box_width_m", "car") == [0, 0, 0, 0, 0, 0, 0, 4, 0, 0, 0]
    assert bins(document, "box_height_m", "car") == [0, 0, 0, 0, 4, 0, 0, 0, 0, 0, 0]
    # The pedestrian: 0.5 long and wide, 1.75 high.
    assert bins(document, "box_length_m", "pedestrian")[2] == 1
    assert bins(document, "box_width_m", "pedestrian")[3] == 1
    assert bins(document, "box_height_m", "pedestrian")[4] == 1
    names = [(row["name"], row["class"]) for row in cast(list[Any], document["measures"])]
    assert ("box_length_m", None) not in names


def test_timing_and_pose_steps_come_from_the_pose_times(tmp_path: Path) -> None:
    document = dataset_stats(write_root(tmp_path, known_scene()))
    timing = cast(dict[str, Any], document["timing"])
    nearest_definition = measure(document, "cross_agent_time_difference_ms")["definition"]
    definition = timing.pop("definition")
    # The limits are values of the document; the definitions name them and hold no number.
    for key in ("gap_factor", "sync_tolerance_us", "nearest_tolerance_us"):
        assert key in definition
        assert timing[key] == getattr(Thresholds(), key)
    assert "nearest_tolerance_us" in nearest_definition and "1 s" not in nearest_definition
    assert timing == {
        "gap_factor": 1.5,
        "sync_tolerance_us": 0,
        "nearest_tolerance_us": 1_000_000,
        "agents_timed": 2,
        "intervals": 3,  # two for the car, one for the unit
        "gaps": 0,
        "missing_frames": 0,
        "cross_agent_queries": 3,  # the car's three poses against the unit
        "cross_agent_misses": 1,  # the unit has no pose at 0.2 s
    }
    # Every interval is 100 ms: the bin [100, 120).
    assert bins(document, "pose_interval_ms") == [0, 0, 0, 0, 0, 0, 3, 0, 0, 0, 0, 0, 0]
    # Both agents run at 10 Hz: the bin [8, 12).
    assert bins(document, "nominal_rate_hz") == [0, 0, 0, 0, 0, 2, 0, 0, 0, 0, 0, 0]
    # Nearest unit pose to the car's poses: 0, 0 and 100 ms away.
    assert bins(document, "cross_agent_time_difference_ms") == [0, 2, 0, 0, 0, 0, 0, 1, 0, 0, 0]
    assert measure(document, "cross_agent_time_difference_ms")["left_out"] == 0
    # The car moves 1.2 m per 0.1 s (12 m/s, twice); the unit stands still (0 m/s, once).
    assert bins(document, "pose_step_speed_m_s") == [0, 1, 0, 0, 0, 0, 2, 0, 0, 0, 0, 0]


def test_the_limits_in_the_document_are_the_ones_the_numbers_were_computed_with(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(compute, "Thresholds", lambda: Thresholds(nearest_tolerance_us=50_000))
    document = dataset_stats(write_root(tmp_path, known_scene()))
    assert cast(dict[str, Any], document["timing"])["nearest_tolerance_us"] == 50_000
    # The unit's nearest pose to the car's third is 100 ms away: further than 50 ms now.
    row = measure(document, "cross_agent_time_difference_ms")
    assert (row["summary"]["count"], row["left_out"]) == (2, 1)
    assert bins(document, "cross_agent_time_difference_ms") == [0, 2, 0, 0, 0, 0, 0, 0, 0, 0, 0]
    check_stats(json.loads(dump_stats(document)))


def test_a_dataset_without_visibility_says_not_recorded_and_bins_no_zeros(tmp_path: Path) -> None:
    document = dataset_stats(write_root(tmp_path, known_scene()))
    coverage = cast(dict[str, dict[str, Any]], document["coverage"])
    assert coverage["visibility"]["status"] == "not_recorded"
    assert coverage["visibility"]["reason"] == "No box in these scenes has a visibility value."
    assert coverage["visibility"]["boxes"] == 5
    assert coverage["visibility"]["with_value"] == 0
    assert coverage["visibility"]["share"] is None
    assert coverage["track_id"]["status"] == "not_recorded"
    # Two agents, but no track id is shared: agreement has no numbers, and says why.
    for name in ("centre_error_m", "yaw_error_deg", "size_error_m"):
        row = measure(document, f"shared_track_{name}")
        assert row["status"] == "not_recorded"
        assert row["reason"] == "No track id is shared by two agents in these scenes."
        assert row["histogram"] is None
        assert row["summary"]["count"] == 0 and row["summary"]["median"] is None


def test_shared_tracks_give_agreement_and_visibility_gives_a_share(tmp_path: Path) -> None:
    document = dataset_stats(write_root(tmp_path, agreeing_scene()))
    # 0.25 m is in [0.2, 0.5); 30 degrees in [20, 45); 0.5 m of length in [0.5, 1).
    assert bins(document, "shared_track_centre_error_m") == [0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0]
    assert bins(document, "shared_track_yaw_error_deg") == [0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0]
    assert bins(document, "shared_track_size_error_m") == [0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0]
    definition = measure(document, "shared_track_centre_error_m")["definition"]
    assert "It is not sensor noise or pose noise" in definition
    coverage = cast(dict[str, dict[str, Any]], document["coverage"])
    assert coverage["visibility"] == {
        "definition": coverage["visibility"]["definition"],
        "status": "measured",
        "reason": None,
        "boxes": 2,
        "with_value": 1,
        "share": 0.5,
    }
    assert coverage["track_id"]["share"] == 1.0


def test_agreement_and_timing_equal_the_validate_report_of_the_same_root(tmp_path: Path) -> None:
    write_root(tmp_path, agreeing_scene(), cooperative_scene(), known_scene())
    document = dataset_stats(tmp_path)
    aggregate = cast(dict[str, Any], validate_root(tmp_path)["aggregate"])
    centre = measure(document, "shared_track_centre_error_m")["summary"]
    assert centre["count"] == aggregate["shared_track_pairs"] == 2
    assert centre == aggregate["shared_center_error_m"]
    yaw = measure(document, "shared_track_yaw_error_deg")["summary"]
    assert yaw == aggregate["shared_yaw_error_deg"]
    timing = cast(dict[str, Any], document["timing"])
    assert timing["missing_frames"] == aggregate["missing_frames"]
    assert timing["cross_agent_queries"] == aggregate["cross_agent_queries"]
    assert timing["cross_agent_misses"] == aggregate["cross_agent_misses_at_sync_tolerance"]
    nearest = measure(document, "cross_agent_time_difference_ms")
    assert nearest["summary"]["count"] == aggregate["nearest_abs_dt_us"]["count"]
    assert nearest["summary"]["max"] * 1000.0 == aggregate["nearest_abs_dt_us"]["max"]
    assert measure(document, "pose_step_speed_m_s")["summary"]["max"] == aggregate["max_speed_m_s"]


def test_one_agent_scenes_have_no_cross_agent_numbers(tmp_path: Path) -> None:
    alone = Agent("car-a", AgentType.VEHICLE, (pose(0, 0.0), pose(100_000, 1.0)))
    solo = scene("solo", (alone,), (box("car-a", 0, (3.0, 4.0, 0.0), track="1"),))
    document = dataset_stats(write_root(tmp_path, solo))
    assert bins(document, "agents_per_scene") == [0, 1, 0, 0, 0, 0, 0, 0, 0]
    nearest = measure(document, "cross_agent_time_difference_ms")
    assert nearest["status"] == "not_applicable"
    assert nearest["reason"] == "No scene has two agents with poses."
    assert nearest["histogram"] is None
    for name in ("centre_error_m", "yaw_error_deg", "size_error_m"):
        row = measure(document, f"shared_track_{name}")
        assert (row["status"], row["reason"]) == ("not_applicable", "No scene has two agents.")
    assert cast(dict[str, Any], document["timing"])["cross_agent_queries"] == 0
    check_stats(json.loads(dump_stats(document)))


def test_boxes_without_a_pose_at_their_time_are_not_called_no_boxes(tmp_path: Path) -> None:
    alone = Agent("car-a", AgentType.VEHICLE, (pose(0, 0.0), pose(100_000, 1.0)))
    between = tuple(box("car-a", 50_000, (float(number), 4.0, 0.0)) for number in range(3))
    document = dataset_stats(write_root(tmp_path, scene("between", (alone,), between)))
    assert cast(dict[str, int], document["totals"])["boxes"] == 3
    assert document["classes"] == {"car": 3}
    row = measure(document, "object_range_m")
    assert (row["status"], row["left_out"], row["histogram"]) == ("not_recorded", 3, None)
    assert row["reason"] == "No box has a pose of its agent at exactly its time."
    check_stats(json.loads(dump_stats(document)))


def test_agents_whose_poses_are_far_apart_in_time_are_not_called_one_agent(
    tmp_path: Path,
) -> None:
    early = Agent("car-a", AgentType.VEHICLE, (pose(0, 0.0), pose(100_000, 1.0)))
    late = Agent("car-b", AgentType.VEHICLE, (pose(5_000_000, 0.0), pose(5_100_000, 1.0)))
    document = dataset_stats(write_root(tmp_path, scene("apart", (early, late), ())))
    timing = cast(dict[str, Any], document["timing"])
    assert (timing["cross_agent_queries"], timing["cross_agent_misses"]) == (2, 2)
    row = measure(document, "cross_agent_time_difference_ms")
    assert (row["status"], row["left_out"], row["histogram"]) == ("not_recorded", 2, None)
    assert row["reason"] == (
        "No other agent has a pose within 1 s of a pose of the reference agent."
    )
    # A scene without boxes: this is the case the "no boxes" reason is for.
    assert measure(document, "object_range_m")["reason"] == "These scenes have no boxes."
    assert measure(document, "object_range_m")["left_out"] == 0
    check_stats(json.loads(dump_stats(document)))


def test_a_shared_track_never_seen_by_two_agents_at_one_time_says_so(tmp_path: Path) -> None:
    first = Agent("car-a", AgentType.VEHICLE, (pose(0, 0.0), pose(100_000, 1.0)))
    second = Agent("car-b", AgentType.VEHICLE, (pose(0, 20.0), pose(100_000, 21.0)))
    turns = (
        box("car-a", 0, (10.0, 0.0, 0.0), track="7"),
        box("car-b", 100_000, (10.0, 0.0, 0.0), track="7"),
    )
    taking_turns = scene("turns", (first, second), turns)
    assert [item.track_id for item in taking_turns.objects] == ["7"]  # the id is shared
    document = dataset_stats(write_root(tmp_path, taking_turns))
    for name in ("centre_error_m", "yaw_error_deg", "size_error_m"):
        row = measure(document, f"shared_track_{name}")
        assert (row["status"], row["histogram"]) == ("not_recorded", None)
        assert row["reason"] == (
            "No shared track has boxes of two agents at one time that can be compared."
        )


def _crowded_pair() -> Any:
    """``agreeing_scene`` with four more boxes per agent, none with a track id, set
    among the two boxes of track 7. Each unshared box sits exactly on one of the other
    agent's, so pairing by nearest centre would pair all four."""
    pair = agreeing_scene()
    crowd = [
        box(agent_id, 0, (float(number), 30.0, 0.0))
        for number in range(4)
        for agent_id in ("car-a", "car-b")
    ]
    first, second = pair.annotations
    return scene("crowded", pair.agents, (crowd[0], first, *crowd[1:5], second, *crowd[5:]))


def test_only_boxes_of_shared_tracks_reach_the_agreement_helper(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    given: list[tuple[str | None, ...]] = []

    def spy(scene_cut: Any, limits: Any, pools: Any) -> dict[str, object]:
        given.append(tuple(item.track_id for item in scene_cut.annotations))
        return agreement(scene_cut, limits, pools)

    monkeypatch.setattr(compute, "agreement", spy)
    root = write_root(tmp_path / "crowded", _crowded_pair())
    document = dataset_stats(root)
    assert given == [("7", "7")]
    # The shared-track numbers are still the ones validate finds on every box of the
    # scene, where the nearest-centre stage also runs and pairs the four other boxes.
    aggregate = cast(dict[str, Any], validate_root(root)["aggregate"])
    assert aggregate["computed_pairs"] == 4
    centre = measure(document, "shared_track_centre_error_m")["summary"]
    assert centre == aggregate["shared_center_error_m"] and centre["count"] == 1
    yaw = measure(document, "shared_track_yaw_error_deg")["summary"]
    assert yaw == aggregate["shared_yaw_error_deg"]
    # Two agents without a shared track id: the helper is not called at all.
    given.clear()
    dataset_stats(write_root(tmp_path / "plain", known_scene()))
    assert given == []


def test_shared_tracks_count_when_another_box_of_the_agents_cannot_be_placed(
    tmp_path: Path,
) -> None:
    # car-a has no pose at 50 ms, so its body-frame box at that time has no place in the
    # world. On every box of the scene the helper then gives up on the two agents at that
    # time; the statistics hand it the boxes of track 7 only and keep that pair.
    first = Agent("car-a", AgentType.VEHICLE, (pose(0, 0.0), pose(100_000, 1.0)))
    second = Agent("car-b", AgentType.VEHICLE, (pose(50_000, 20.0),))
    boxes = (
        box("car-a", 50_000, (10.0, 0.0, 0.0), track="7"),
        box("car-b", 50_000, (10.0, 0.25, 0.0), track="7"),
        box("car-a", 50_000, (5.0, 0.0, 0.0), frame=BoxFrame.BODY),
        box("car-b", 50_000, (5.0, 0.0, 0.0)),
    )
    root = write_root(tmp_path, scene("gap", (first, second), boxes))
    document = dataset_stats(root)
    centre = measure(document, "shared_track_centre_error_m")["summary"]
    assert (centre["count"], centre["max"]) == (1, 0.25)
    assert cast(dict[str, Any], validate_root(root)["aggregate"])["shared_track_pairs"] == 0


def test_no_point_data_is_read(tmp_path: Path) -> None:
    root = write_root(tmp_path, cooperative_scene())
    folder = tmp_path / "coop-fixture"
    assert (folder / "points.bin").stat().st_size == 16  # one sweep of one point
    first = dump_stats(dataset_stats(root))
    assert json.loads(first)["unreadable"] == []
    # The index still lists the sweep, so anything that reads point data now fails.
    (folder / "points.bin").unlink()
    with pytest.raises(FileNotFoundError):
        read_scene(folder)
    assert dump_stats(dataset_stats(root)) == first
    (folder / "point_index.parquet").unlink()
    assert dump_stats(dataset_stats(root)) == first


def test_the_document_says_what_its_counts_and_tables_mean(tmp_path: Path) -> None:
    document = dataset_stats(write_root(tmp_path, known_scene()))
    definitions = cast(dict[str, str], document["definitions"])
    assert definitions == DEFINITIONS
    assert sorted(definitions) == ["adapters", "agent_types", "classes", "totals", "unreadable"]
    assert "samples: distinct pose times of a scene" in definitions["totals"]
    assert "agents: agents, counted once per scene" in definitions["totals"]
    assert "an object that two agents have a box for counts twice" in definitions["totals"]
    assert "unknown: the scene folder records no adapter" in definitions["adapters"]
    assert "No number in this document includes them" in definitions["unreadable"]


def test_an_empty_root_is_refused_with_what_to_do(tmp_path: Path) -> None:
    (tmp_path / "notes").mkdir()
    with pytest.raises(DatasetStatsError) as raised:
        dataset_stats(tmp_path)
    message = str(raised.value)
    assert "There are no scene folders in" in message
    assert "A scene folder contains manifest.json" in message
    assert "prepare the dataset first" in message
    with pytest.raises(DatasetStatsError, match="is not a folder. Pass the folder"):
        dataset_stats(tmp_path / "missing")


def _break_manifest_json(folder: Path) -> None:
    (folder / "manifest.json").write_text("{not json", encoding="utf-8")


def _break_manifest_keys(folder: Path) -> None:
    (folder / "manifest.json").write_text("{}", encoding="utf-8")


def _break_table(folder: Path) -> None:
    (folder / "poses.parquet").unlink()


@pytest.mark.parametrize(
    ("damage", "error"),
    [
        (_break_manifest_json, "JSONDecodeError"),
        (_break_manifest_keys, "KeyError"),
        (_break_table, "FileNotFoundError"),
    ],
)
def test_an_unreadable_scene_is_left_out_and_named(tmp_path: Path, damage: Any, error: str) -> None:
    write_root(tmp_path, known_scene(), replace(known_scene(), scene_id="beta"))
    damage(tmp_path / "beta")
    document = dataset_stats(tmp_path)
    # The folder name and the kind of error, never the message: a message can hold a path.
    assert document["unreadable"] == [{"folder": "beta", "error": error}]
    assert document["totals"] == {"scenes": 1, "samples": 3, "agents": 2, "boxes": 5}
    assert str(tmp_path) not in dump_stats(document)
    check_stats(json.loads(dump_stats(document)))


def test_a_root_where_nothing_can_be_read_is_refused(tmp_path: Path) -> None:
    write_root(tmp_path, known_scene())
    _break_manifest_json(tmp_path / "alpha")
    with pytest.raises(DatasetStatsError) as raised:
        dataset_stats(tmp_path)
    assert "None of the 1 scene folders" in str(raised.value)
    assert "`coperceive validate`" in str(raised.value)


def test_the_same_scenes_give_the_same_bytes_and_no_path_user_or_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The pinned account and host are also folder names of the root, so a document that
    # embedded the root, the user or the host would contain one of them.
    for variable in ("USER", "LOGNAME", "USERNAME"):
        monkeypatch.setenv(variable, "pinned-account")
    monkeypatch.setenv("HOME", str(tmp_path / "pinned-account"))
    monkeypatch.setattr(socket, "gethostname", lambda: "pinned-host")
    root = tmp_path / "pinned-account" / "pinned-host" / "scenes"
    write_root(root, known_scene(), agreeing_scene(), cooperative_scene())
    first = dump_stats(dataset_stats(root))
    second = dump_stats(dataset_stats(root))
    assert first == second
    assert first.endswith("}\n")
    for leak in ("pinned-account", "pinned-host", str(tmp_path), tmp_path.name):
        assert leak not in first
    # No absolute path of any kind: nothing that looks like /a/b.
    assert re.search(r"/[\w.-]+/[\w.-]+", first) is None
    # A label is the only thing the caller adds.
    labelled = dataset_stats(root, label="my scenes")
    assert labelled["label"] == "my scenes"
    assert {**labelled, "label": "x"} == {**json.loads(first), "label": "x"}


def test_the_adapter_name_of_a_prepared_scene_is_the_default_label(tmp_path: Path) -> None:
    write_root(tmp_path, known_scene(), agreeing_scene())
    (tmp_path / "alpha" / "COMPLETE.json").write_text('{"adapter": "generic"}', encoding="utf-8")
    document = dataset_stats(tmp_path)
    assert document["adapters"] == {"generic": 1, "unknown": 1}
    assert document["label"] == "generic+unknown"


def test_a_scene_id_and_a_label_utf8_cannot_hold_are_written_and_read_back(
    tmp_path: Path,
) -> None:
    root = write_root(tmp_path / "root", known_scene())
    manifest = root / "alpha" / "manifest.json"
    loaded = json.loads(manifest.read_text(encoding="utf-8"))
    loaded["scene_id"] = "half\ud800pair"  # valid JSON, and not a character UTF-8 can hold
    manifest.write_text(json.dumps(loaded), encoding="utf-8")
    document = dataset_stats(root, label="raw\udcffbyte")  # an undecodable byte from a shell
    out = tmp_path / "stats.json"
    write_text(out, dump_stats(document))
    assert b'"scene_id": "half\\ud800pair"' in out.read_bytes()
    again = check_stats(json.loads(out.read_text(encoding="utf-8")))
    assert again == json.loads(json.dumps(document))
    assert again["scenes"][0]["scene_id"] == "half\ud800pair"
    assert again["label"] == "raw\udcffbyte"


# --- the schema and the checker ---------------------------------------------------------


def test_documents_match_the_schema_and_the_packaged_copy_is_the_docs_file(
    tmp_path: Path,
) -> None:
    assert schema_text() == SCHEMA_PATH.read_text(encoding="utf-8")
    schema = json.loads(schema_text())
    for index, item in enumerate((known_scene(), agreeing_scene(), cooperative_scene())):
        document = json.loads(dump_stats(dataset_stats(write_root(tmp_path / str(index), item))))
        validate_schema(document, schema)
        assert check_stats(document) is document


def test_the_schema_uses_only_keywords_the_checker_applies() -> None:
    applied = {
        "$ref",
        "additionalProperties",
        "const",
        "enum",
        "items",
        "maximum",
        "minItems",
        "minLength",
        "minimum",
        "properties",
        "required",
        "type",
    }
    notes = {"$schema", "$id", "title", "description", "$defs"}
    used: set[str] = set()

    def walk(node: object, is_schema: bool) -> None:
        if isinstance(node, dict):
            for key, value in cast(dict[str, object], node).items():
                if is_schema:
                    used.add(key)
                # The keys of properties and $defs are names, not keywords.
                walk(value, key not in {"properties", "$defs"} or not is_schema)
        elif isinstance(node, list):
            for value in cast(list[object], node):
                walk(value, is_schema)

    walk(json.loads(schema_text()), True)
    assert used - notes <= applied


def _drop_measures(document: dict[str, Any]) -> None:
    del document["measures"]


def _add_key(document: dict[str, Any]) -> None:
    document["root"] = "/somewhere"


def _wrong_format(document: dict[str, Any]) -> None:
    document["format"] = "coperceive-failures"


def _newer_version(document: dict[str, Any]) -> None:
    document["format_version"] = 2


def _negative_bin(document: dict[str, Any]) -> None:
    document["measures"][0]["histogram"]["counts"][0] = -1


def _bins_do_not_add_up(document: dict[str, Any]) -> None:
    document["measures"][0]["histogram"]["above"] += 1


def _other_edges(document: dict[str, Any]) -> None:
    document["measures"][0]["histogram"]["edges"][0] = 0.5


def _measured_without_values(document: dict[str, Any]) -> None:
    document["measures"][0]["histogram"] = None


def _unknown_measure(document: dict[str, Any]) -> None:
    document["measures"][0]["name"] = "made_up"


def _repeated_measure(document: dict[str, Any]) -> None:
    document["measures"].append(copy.deepcopy(document["measures"][0]))


def _bad_status(document: dict[str, Any]) -> None:
    document["coverage"]["visibility"]["status"] = "zero"


def _scene_count(document: dict[str, Any]) -> None:
    document["totals"]["scenes"] = 7


def _sample_total(document: dict[str, Any]) -> None:
    document["totals"]["samples"] = 4


def _box_total(document: dict[str, Any]) -> None:
    document["totals"]["boxes"] = 6


def _agent_type_count(document: dict[str, Any]) -> None:
    document["agent_types"]["vehicle"] = 2


def _without(document: dict[str, Any], name: str, category: str | None) -> None:
    rows = document["measures"]
    document["measures"] = [row for row in rows if (row["name"], row["class"]) != (name, category)]


def _no_range_row(document: dict[str, Any]) -> None:
    _without(document, "object_range_m", None)


def _no_row_for_a_class(document: dict[str, Any]) -> None:
    _without(document, "box_height_m", "pedestrian")


def _class_on_a_measure_without_classes(document: dict[str, Any]) -> None:
    measure(document, "object_range_m")["class"] = "car"


def _row_for_a_class_not_counted(document: dict[str, Any]) -> None:
    measure(document, "box_height_m", "car")["class"] = "lorry"


def _coverage_measured_without_values(document: dict[str, Any]) -> None:
    document["coverage"]["visibility"].update(status="measured", reason=None)


def _coverage_more_values_than_boxes(document: dict[str, Any]) -> None:
    document["coverage"]["track_id"].update(status="measured", reason=None, with_value=6, share=1)


def _coverage_other_box_count(document: dict[str, Any]) -> None:
    document["coverage"]["visibility"]["boxes"] = 4


def _coverage_other_share(document: dict[str, Any]) -> None:
    document["coverage"]["track_id"].update(status="measured", reason=None, with_value=2, share=0.5)


@pytest.mark.parametrize(
    ("mutate", "message", "schema_refuses"),
    [
        (_drop_measures, "does not match its schema: $: missing measures", True),
        (_add_key, "does not match its schema: $: unexpected root", True),
        (_wrong_format, "is not a dataset statistics document", True),
        (_newer_version, "has format version 2. This coperceive reads version 1", True),
        (_negative_bin, "$.measures[0].histogram.counts[0]: -1.0 is below 0", True),
        (_bad_status, "$.coverage.visibility.status: 'zero' is not one of", True),
        (_bins_do_not_add_up, "measure agents_per_scene: its bins do not add up", False),
        (_other_edges, "its bin edges are not the edges of format version 1", False),
        (_measured_without_values, "its status, reason and values do not agree", False),
        (_unknown_measure, "measure made_up: unknown or repeated measure", False),
        (_repeated_measure, "measure agents_per_scene: unknown or repeated measure", False),
        (_scene_count, "totals.scenes is not the number of scenes", False),
        (_sample_total, "totals.samples is not what its scenes and count tables add up", False),
        (_box_total, "totals.boxes is not what its scenes and count tables add up", False),
        (_agent_type_count, "totals.agents is not what its scenes and count tables", False),
        (_no_range_row, "its measures are not one row for each measure", False),
        (_no_row_for_a_class, "the box sizes once for each class under classes", False),
        (_class_on_a_measure_without_classes, "its measures are not one row for each", False),
        (_row_for_a_class_not_counted, "its measures are not one row for each", False),
        (_coverage_measured_without_values, "coverage.visibility: its status, reason", False),
        (_coverage_more_values_than_boxes, "coverage.track_id: its status, reason and", False),
        (_coverage_other_box_count, "coverage.visibility: its status, reason and", False),
        (_coverage_other_share, "coverage.track_id: its status, reason and counts", False),
    ],
)
def test_a_document_that_is_not_right_is_refused_with_the_place(
    tmp_path: Path, mutate: Any, message: str, schema_refuses: bool
) -> None:
    document = json.loads(dump_stats(dataset_stats(write_root(tmp_path, known_scene()))))
    mutate(document)
    with pytest.raises(DatasetStatsError) as raised:
        check_stats(document, source="stats.json")
    assert str(raised.value).startswith("stats.json")
    assert message in str(raised.value)
    assert "`coperceive dataset stats`" in str(raised.value)
    # The published schema alone refuses what a schema can express.
    if schema_refuses:
        with pytest.raises(SchemaError):
            validate_schema(document, json.loads(SCHEMA_PATH.read_text(encoding="utf-8")))
    else:
        validate_schema(document, json.loads(SCHEMA_PATH.read_text(encoding="utf-8")))


def test_something_that_is_not_an_object_is_refused() -> None:
    with pytest.raises(DatasetStatsError, match="is not a JSON object"):
        check_stats(["not", "a", "document"])


# --- the fixed bins and the guide --------------------------------------------------------


def test_bin_edges_are_fixed_ascending_and_the_ones_the_guide_lists() -> None:
    guide = GUIDE.read_text(encoding="utf-8")
    assert len(BY_NAME) == len(MEASURES) == 14
    for item in MEASURES:
        assert list(item.edges) == sorted(set(item.edges)), item.name
        edges = ", ".join(f"{edge:g}" for edge in item.edges)
        assert f"| `{item.name}` | {item.unit} | {edges} |" in guide, item.name


def test_the_worked_example_in_the_guide_is_what_the_command_writes(tmp_path: Path) -> None:
    guide = GUIDE.read_text(encoding="utf-8")
    example = guide.split("## A worked example", 1)[1]
    block = example.split("```json\n", 1)[1].split("```", 1)[0]
    document = json.loads(dump_stats(dataset_stats(write_root(tmp_path, known_scene()))))
    assert json.loads(block) == measure(document, "object_range_m")


# --- where the document goes -------------------------------------------------------------


def test_the_default_place_is_beside_the_scenes_and_is_not_listed_as_a_scene(
    tmp_path: Path,
) -> None:
    write_root(tmp_path, known_scene())
    assert stats_target(tmp_path, None) == tmp_path / SIDECAR
    assert SIDECAR.parts == (".coperceive-index", "dataset-stats.json")
    (tmp_path / SIDECAR).parent.mkdir()
    (tmp_path / SIDECAR).write_text("{}", encoding="utf-8")
    assert [path.name for path in scene_directories(tmp_path)] == ["alpha"]


def test_nothing_is_written_inside_a_scene_folder_or_under_a_file(tmp_path: Path) -> None:
    write_root(tmp_path, known_scene())
    with pytest.raises(DatasetStatsError, match="is one scene folder.*Pass --out FILE"):
        stats_target(tmp_path / "alpha", None)
    elsewhere = tmp_path / "out" / "deeper" / "stats.json"
    assert stats_target(tmp_path / "alpha", elsewhere) == elsewhere
    assert not (tmp_path / "out").exists()  # the check itself creates nothing
    with pytest.raises(DatasetStatsError, match="is a folder. Pass --out with the name"):
        stats_target(tmp_path, tmp_path / "alpha")
    blocked = tmp_path / "alpha" / "manifest.json" / "stats.json"
    with pytest.raises(DatasetStatsError, match="is not a folder you can write to"):
        stats_target(tmp_path, blocked)


# --- the command -------------------------------------------------------------------------


def test_the_command_writes_beside_the_scenes_or_where_out_says(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    first = write_root(tmp_path / "a", known_scene())
    second = write_root(tmp_path / "b", known_scene(last_height=2.6))
    main(["dataset", "stats", str(first), "--label", "a"])
    out = capsys.readouterr()
    assert out.err == ""
    assert f"wrote {first / SIDECAR}\n" in out.out
    assert "scenes 1 samples 3 agents 2 boxes 5 unreadable 0 in " in out.out
    written = (first / SIDECAR).read_bytes()
    assert written == dump_stats(dataset_stats(first, label="a")).encode("utf-8")
    assert b"\r" not in written
    elsewhere = tmp_path / "out" / "b.json"
    main(["dataset", "stats", str(second), "--label", "b", "--out", str(elsewhere)])
    assert f"wrote {elsewhere}\n" in capsys.readouterr().out
    assert not (second / SIDECAR.parts[0]).exists()
    assert check_stats(json.loads(elsewhere.read_text(encoding="utf-8")))["label"] == "b"


def test_the_demo_scene_goes_through_the_command(tmp_path: Path) -> None:
    scenes = create(tmp_path / "demo", seed=0).scenes
    main(["dataset", "stats", str(scenes)])
    document = check_stats(json.loads((scenes / SIDECAR).read_text(encoding="utf-8")))
    assert [row["scene_id"] for row in document["scenes"]] == ["demo-junction"]
    assert document["label"] == "+".join(document["adapters"])
    assert document["totals"]["samples"] > 0 and document["totals"]["boxes"] > 0
    # The dot folder beside the scene is not a scene to any listing.
    assert [path.name for path in scene_directories(scenes)] == ["demo-junction"]


def test_stats_tells_what_it_left_out_and_what_to_do(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_root(tmp_path, known_scene(), replace(known_scene(), scene_id="beta"))
    (tmp_path / "beta" / "manifest.json").write_text("{", encoding="utf-8")
    out_file = tmp_path / "stats.json"
    main(["dataset", "stats", str(tmp_path), "--out", str(out_file)])
    out = capsys.readouterr()
    assert "scenes 1 samples 3 agents 2 boxes 5 unreadable 1 in " in out.out
    assert out.err == (
        "coperceive dataset stats: could not read 1 of 2 scene folders, so the statistics "
        f"leave them out: beta (JSONDecodeError). Run `coperceive validate {tmp_path}` to "
        "see each error, or prepare those scenes again.\n"
    )
    written = check_stats(json.loads(out_file.read_text(encoding="utf-8")))
    assert written["unreadable"] == [{"folder": "beta", "error": "JSONDecodeError"}]


def test_stats_refuses_an_empty_root_and_a_single_scene_without_out(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(SystemExit) as raised:
        main(["dataset", "stats", str(empty)])
    assert raised.value.code == 1
    err = capsys.readouterr().err
    assert err.startswith(f"coperceive dataset stats: There are no scene folders in {empty}.")
    assert "prepare the dataset first" in err
    assert list(empty.iterdir()) == []
    alpha = write_root(tmp_path / "root", known_scene()) / "alpha"
    before = sorted(path.name for path in alpha.iterdir())
    with pytest.raises(SystemExit) as raised:
        main(["dataset", "stats", str(alpha)])
    assert raised.value.code == 1
    err = capsys.readouterr().err
    assert "is one scene folder, and nothing is written inside a scene folder" in err
    assert "Pass --out FILE" in err
    assert sorted(path.name for path in alpha.iterdir()) == before


def test_help_says_what_the_command_reads_and_writes(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as raised:
        build_parser("dataset").parse_args(["dataset", "stats", "--help"])
    assert raised.value.code == 0
    text = " ".join(capsys.readouterr().out.split())
    for expected in ("never point data", "may be a small sample", "--out OUT", "--label LABEL"):
        assert expected in text, expected
    # The cost is stated where the user meets the command.
    assert "square of the poses per agent times the square of the number of agents" in text


def test_the_format_and_its_checker_load_no_table_reader() -> None:
    probe = (
        "import sys, json\n"
        "import coperceive.dataset_stats.spec\n"
        "print(json.dumps(sorted({name.split('.')[0] for name in sys.modules})))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", probe], check=True, capture_output=True, text=True, timeout=120
    )
    loaded = set(json.loads(done.stdout.strip().splitlines()[-1]))
    assert not loaded & {"numpy", "pyarrow", "PIL", "yaml", "matplotlib"}
