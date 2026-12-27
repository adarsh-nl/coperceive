# SPDX-License-Identifier: Apache-2.0
"""``--agents`` of ``model run``: part of the scene cache's comparison and of ``run.json``.

The fake plugin reports one car per requested agent and frame, so the agents of the boxes
are the agents the model was asked for.
"""

from __future__ import annotations

import json
import os
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
from coperceive.cli import main
from coperceive.evaluation.predictions import PredictionBox, read_boxes, read_run_meta
from coperceive.models import batch
from coperceive.models.batch import BatchError, BatchReport, RunOptions, run_batch
from coperceive.models.spec import load_manifest
from coperceive.robustness.sweep import SweepOptions, default_eval, load_grid, run_sweep
from coperceive.store import write_scene

from tests.cooperative import cooperative_scene
from tests.fake_model_plugin import MANIFEST as FAKE

ALL = ("mast", "uav", "vehicle")
Agents = tuple[str, ...] | None


@pytest.fixture
def scenes(tmp_path: Path) -> Path:
    root = tmp_path / "scenes"
    write_scene(replace(cooperative_scene(), scene_id="coop"), root / "coop")
    return root


def _second_scene(scenes: Path) -> None:
    write_scene(replace(cooperative_scene(), scene_id="coop2"), scenes / "coop2")


def _out(scenes: Path) -> Path:
    return scenes.parent / "predictions"


def _run(
    scenes: Path,
    agents: Agents = None,
    *,
    force: bool = False,
    cache: bool = True,
    run_id: str = "r1",
    scene_ids: tuple[str, ...] | None = None,
    misbehave: str = "",
) -> BatchReport:
    options = RunOptions(
        agent_ids=agents,
        force=force,
        cache=cache,
        scene_ids=scene_ids,
        options={"misbehave": misbehave},
    )
    env = {"PATH": os.environ.get("PATH", "/usr/bin"), "HOME": str(scenes.parent)}
    created = "2026-12-26T12:00:00Z"
    manifest = load_manifest(FAKE)
    return run_batch(
        manifest, scenes, _out(scenes), run_id, options, created_utc=created, parent_env=env
    )


def _boxes(scenes: Path, run_id: str = "r1", scene: str = "coop") -> tuple[PredictionBox, ...]:
    return read_boxes(_out(scenes), run_id, scene)


def _box_agents(scenes: Path, scene: str = "coop") -> tuple[str, ...]:
    return tuple(sorted({box.agent_id for box in _boxes(scenes, scene=scene)}))


def _provenance(scenes: Path, run_id: str = "r1") -> dict[str, object]:
    return dict(read_run_meta(_out(scenes), run_id).provenance or {})


def _as_an_earlier_coperceive_left_it(scenes: Path, run_id: str = "r1") -> None:
    """Take the agents out of the run record and out of every cached scene."""
    run = _out(scenes) / run_id
    document = cast(dict[str, Any], json.loads((run / "run.json").read_text(encoding="utf-8")))
    document["provenance"].pop("agents")
    (run / "run.json").write_text(json.dumps(document), encoding="utf-8")
    entries = list(run.glob("cache/*/*/*/*/result.json"))
    assert entries
    for path in entries:
        entry = cast(dict[str, Any], json.loads(path.read_text(encoding="utf-8")))
        entry["options"].pop("run.agents")
        path.write_text(json.dumps(entry), encoding="utf-8")


CHANGES: list[tuple[Agents, Agents]] = [
    (None, ("vehicle",)),
    (("vehicle",), None),
    (("vehicle",), ("uav",)),
    (("vehicle",), ("uav", "vehicle")),
    (("uav", "vehicle"), ("vehicle",)),
]


@pytest.mark.parametrize(("before", "now"), CHANGES)
@pytest.mark.parametrize("cache", [True, False])
def test_force_with_other_agents_gives_the_boxes_of_a_fresh_run(
    scenes: Path, before: Agents, now: Agents, cache: bool
) -> None:
    _run(scenes, before)
    fresh = _run(scenes, now, run_id="fresh")
    report = _run(scenes, now, force=True, cache=cache)
    assert (report.cache_hits, report.frames_run) == (0, fresh.frames_run)
    assert _box_agents(scenes) == (ALL if now is None else tuple(sorted(now)))
    assert _boxes(scenes) == _boxes(scenes, "fresh")
    assert _provenance(scenes)["agents"] == (None if now is None else sorted(now))


@pytest.mark.parametrize(("before", "now"), CHANGES)
def test_other_agents_without_force_are_refused_and_change_nothing(
    scenes: Path, before: Agents, now: Agents
) -> None:
    _run(scenes, before)
    record, boxes = (_out(scenes) / "r1" / "run.json").read_bytes(), _boxes(scenes)
    with pytest.raises(BatchError) as refused:
        _run(scenes, now)

    def told(agents: Agents) -> str:
        return "without --agents" if agents is None else f"with --agents {json.dumps([*agents])}"

    assert str(refused.value) == (
        f"run 'r1' was written {told(before)}, and this run is asked {told(now)}. Use --force to "
        "run its scenes again with these agents, or choose another --run-id"
    )
    assert (_out(scenes) / "r1" / "run.json").read_bytes() == record
    assert _boxes(scenes) == boxes


@pytest.mark.parametrize("agents", [None, ("uav", "vehicle")])
def test_the_same_agents_are_still_answered_from_the_cache(
    scenes: Path, monkeypatch: pytest.MonkeyPatch, agents: Agents
) -> None:
    first = _run(scenes, agents)
    boxes = _boxes(scenes)
    assert first.frames_run > 0

    def no_child(*args: object, **kwargs: object) -> object:
        raise AssertionError("a cached run must not start a plugin process")

    monkeypatch.setattr(batch.PluginProcess, "start", no_child)
    # The order and a repeated id change nothing.
    again = None if agents is None else (*reversed(agents), agents[0])
    assert _run(scenes, again).skipped == ("coop",)
    forced = _run(scenes, again, force=True)
    assert (forced.cache_hits, forced.frames_run) == (1, 0)
    assert _boxes(scenes) == boxes and not forced.agents_unknown
    assert _provenance(scenes)["agents"] == (None if agents is None else sorted(agents))


def test_naming_every_agent_asks_the_model_the_same_as_naming_none(scenes: Path) -> None:
    """The cache compares the agents of the scene; the run record, what was asked for."""
    _run(scenes)
    with pytest.raises(BatchError, match="was written without --agents"):
        _run(scenes, ALL)
    assert _run(scenes, ALL, force=True).cache_hits == 1
    assert _provenance(scenes)["agents"] == list(ALL)


@pytest.mark.parametrize("before", [None, ("vehicle",)])
@pytest.mark.parametrize("now", [None, ("vehicle",)])
def test_a_cached_scene_of_an_earlier_coperceive_is_never_used(
    scenes: Path, before: Agents, now: Agents
) -> None:
    _run(scenes, before)
    _as_an_earlier_coperceive_left_it(scenes)
    report = _run(scenes, now, force=True)
    assert report.cache_hits == 0 and report.frames_run > 0
    assert _box_agents(scenes) == (now or ALL)
    assert _provenance(scenes)["agents"] == (None if now is None else [*now])
    assert _run(scenes, now, force=True).cache_hits == 1  # the scene was cached again


def test_a_run_that_does_not_record_its_agents_stays_unknown_until_it_is_run_again(
    scenes: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _run(scenes, ("vehicle",))
    _as_an_earlier_coperceive_left_it(scenes)
    message = "'r1' does not record which agents .* asked with --agents .*Use --force"
    with pytest.raises(BatchError, match=message):
        _run(scenes, ("vehicle",))
    # Without --agents its scenes are kept, and never recorded as made with every agent.
    for _ in range(2):
        report = _run(scenes)
        assert report.skipped == ("coop",) and report.agents_unknown
        assert "agents" not in _provenance(scenes)
    argv = ["model", "run", "--manifest", str(FAKE), "--scenes", str(scenes)]
    argv += ["--out", str(_out(scenes)), "--run-id", "r1"]
    with pytest.raises(SystemExit) as stopped:
        main(argv)
    assert stopped.value.code == 1
    assert "warning: run 'r1' does not record which agents" in capsys.readouterr().err
    main([*argv, "--force"])
    assert "warning" not in capsys.readouterr().err
    assert _box_agents(scenes) == ALL and _provenance(scenes)["agents"] is None


def test_the_command_line_refuses_other_agents_and_runs_them_with_force(
    scenes: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = ["model", "run", "--manifest", str(FAKE), "--scenes", str(scenes)]
    argv += ["--out", str(_out(scenes)), "--run-id", "r1"]
    main(argv)
    with pytest.raises(SystemExit) as stopped:
        main([*argv, "--agents", "vehicle"])
    assert stopped.value.code == 1
    assert 'asked with --agents ["vehicle"]. Use --force' in capsys.readouterr().err
    main([*argv, "--agents", "vehicle", "--force"])
    assert "cached 0 boxes 4" in capsys.readouterr().out
    assert _box_agents(scenes) == ("vehicle",)


def _slurm(scenes: Path, *more: str) -> list[str]:
    argv = ["model", "run", "--manifest", str(FAKE), "--scenes", str(scenes)]
    argv += ["--out", str(_out(scenes)), "--run-id", "r1", "--slurm"]
    argv += ["--slurm-partition", "test-partition"]
    argv += ["--slurm-scratch-template", "/scratch/$USER/$SLURM_JOB_ID"]
    argv += ["--slurm-logs", str(scenes.parent / "logs")]
    return [*argv, "--slurm-results", str(scenes.parent / "results"), *more]


@pytest.mark.parametrize("recorded", [True, False])
@pytest.mark.parametrize("force", [(), ("--force",)])
def test_a_slurm_job_for_other_agents_is_refused_before_its_script_is_written(
    scenes: Path, capsys: pytest.CaptureFixture[str], recorded: bool, force: tuple[str, ...]
) -> None:
    """The job would run one scene in its own scratch folder and replace the run.json that
    also describes the other scene."""
    _second_scene(scenes)
    _run(scenes)
    if not recorded:
        _as_an_earlier_coperceive_left_it(scenes)
    record = (_out(scenes) / "r1" / "run.json").read_bytes()
    with pytest.raises(SystemExit) as stopped:
        main(_slurm(scenes, "--agents", "vehicle", "--scene-ids", "coop", *force))
    assert stopped.value.code == 1
    said = capsys.readouterr()
    before = "was written without --agents" if recorded else "does not record which agents"
    assert f"run 'r1' {before}" in said.err
    assert 'asked with --agents ["vehicle"]. A Slurm job replaces run.json' in said.err
    assert f"Choose another --run-id, or move {_out(scenes) / 'r1'} away" in said.err
    assert said.out == "" and not (_out(scenes) / ".slurm").exists()
    assert (_out(scenes) / "r1" / "run.json").read_bytes() == record


def test_a_slurm_job_for_the_same_agents_or_a_new_run_is_planned(
    scenes: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    script = _out(scenes) / ".slurm" / "r1.sbatch"
    main(_slurm(scenes, "--agents", "vehicle"))  # no run folder yet
    assert script.is_file()
    _run(scenes, ("vehicle",))
    script.unlink()
    main(_slurm(scenes, "--agents", "vehicle"))
    assert script.is_file() and "does not record" not in capsys.readouterr().err
    # Without --agents a folder that does not say is accepted, as without --slurm.
    _as_an_earlier_coperceive_left_it(scenes)
    script.unlink()
    main(_slurm(scenes))
    assert script.is_file()
    assert "warning: run 'r1' does not record which agents" in capsys.readouterr().err


def test_a_folder_with_scenes_of_different_agents_records_no_agents(scenes: Path) -> None:
    _second_scene(scenes)
    _run(scenes)
    _run(scenes, ("vehicle",), force=True, scene_ids=("coop",))
    assert (_box_agents(scenes), _box_agents(scenes, "coop2")) == (("vehicle",), ALL)
    assert "agents" not in _provenance(scenes)
    # Neither list may now pass the other scene off as its own.
    with pytest.raises(BatchError, match="does not record which agents"):
        _run(scenes, ("vehicle",))
    assert _run(scenes).agents_unknown
    # One scene comes from the cache, the other is run.
    assert _run(scenes, ("vehicle",), force=True).cache_hits == 1
    assert _provenance(scenes)["agents"] == ["vehicle"]
    assert _box_agents(scenes, "coop2") == ("vehicle",)


def test_a_forced_run_that_fails_leaves_no_record_that_covers_the_earlier_boxes(
    scenes: Path,
) -> None:
    """A scene that fails keeps its earlier boxes, so the rerun must not take it as done."""
    _run(scenes)
    failed = _run(scenes, ("vehicle",), force=True, misbehave="bad-agent")
    assert failed.status == "partial" and _box_agents(scenes) == ALL
    assert "agents" not in _provenance(scenes)
    with pytest.raises(BatchError, match="does not record which agents"):
        _run(scenes, ("vehicle",))


def test_a_run_with_no_finished_scene_takes_any_agents(scenes: Path) -> None:
    assert _run(scenes, misbehave="bad-agent").status == "partial"
    assert _run(scenes, ("vehicle",)).completed == ("coop",)
    assert _provenance(scenes)["agents"] == ["vehicle"]


def _sweep(scenes: Path, agents: Agents, *, force: bool = False) -> tuple[str, BatchReport]:
    result = run_sweep(
        SweepOptions(
            manifest=load_manifest(FAKE),
            scenes=scenes,
            out=_out(scenes),
            run_id="sweep",
            grid=load_grid("pose_noise_xy: [0.0]"),
            evals=(default_eval(),),
            model="default",
            agent_ids=agents,
            force=force,
        )
    )
    (cell,) = result.cells
    return cell.run_id, cell.report


def test_a_sweep_keeps_the_cells_of_each_list_apart_and_reads_earlier_ones(scenes: Path) -> None:
    """The agents are in a cell's run id, so an earlier cell without the record is still this
    list's: a sweep can be scored after an upgrade."""
    every, _ = _sweep(scenes, None)
    one, _ = _sweep(scenes, ("vehicle",))
    assert every != one
    assert _provenance(scenes, every)["agents"] is None
    _as_an_earlier_coperceive_left_it(scenes, one)
    again, report = _sweep(scenes, ("vehicle",))
    assert again == one and report.skipped == ("coop",) and not report.agents_unknown
    assert _provenance(scenes, one)["agents"] == ["vehicle"]


def test_a_sweep_refuses_a_cell_that_records_other_agents(scenes: Path) -> None:
    """A cell is a plain run, so ``model run`` can write it again with other agents. The cell's
    run id does not outweigh what its run.json says."""
    cell, _ = _sweep(scenes, ("vehicle",))
    _run(scenes, ("uav",), force=True, run_id=cell)
    record = (_out(scenes) / cell / "run.json").read_bytes()
    with pytest.raises(BatchError, match='was written with --agents \\["uav"\\], and this run is'):
        _sweep(scenes, ("vehicle",))
    assert (_out(scenes) / cell / "run.json").read_bytes() == record
    again, report = _sweep(scenes, ("vehicle",), force=True)
    assert again == cell and report.completed == ("coop",)
    assert {box.agent_id for box in _boxes(scenes, cell)} == {"vehicle"}
    assert _provenance(scenes, cell)["agents"] == ["vehicle"]
