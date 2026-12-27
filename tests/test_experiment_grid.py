# SPDX-License-Identifier: Apache-2.0
"""``coperceive experiment grid`` and ``grid-status``: a grid of experiments as one job array.

The scheduler programs are stand-ins on ``PATH`` that log their calls; no test reaches a real
scheduler. Scenes, experiments, models and checkpoints are synthetic.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from coperceive.cli import main
from coperceive.models.experiment_commands import ExperimentError
from coperceive.models.experiment_grid import expand, load_grid
from coperceive.models.slurm import (
    ARRAY_TASKS_HEADER_2,
    ArrayJob,
    ArrayTask,
    SlurmError,
    array_select_lines,
    array_task_map,
    check_array,
    read_array_task_map,
)
from coperceive.repro.capsule import experiment_id, scene_ids_sha256
from coperceive.store import write_scene

from tests.cooperative import cooperative_scene
from tests.fake_model_plugin import MANIFEST as FAKE

GRID_MANIFEST = FAKE.with_name("grid-model.yaml")
TWO_MODELS = FAKE.with_name("model-two.yaml")
BASH = shutil.which("bash")
RSYNC = shutil.which("rsync")
GRID_ID = "g1"


class Site:
    """The test's folders: scenes, out, logs, results, two checkpoints and the stand-in
    scheduler, which is the whole PATH of the command."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.scenes = root / "scenes"
        write_scene(replace(cooperative_scene(), scene_id="coop"), self.scenes / "coop")
        self.out, self.logs, self.results = root / "out", root / "logs", root / "results"
        self.bin = root / "bin"
        self.bin.mkdir()
        self.log = root / "calls.log"
        self.checkpoints: dict[str, Path] = {}
        for key in ("default", "a", "known-answer", "b"):
            path = root / "ckpt" / key / f"{key}.zip"
            path.parent.mkdir(parents=True)
            path.write_bytes(f"weights of {key}\n".encode())
            self.checkpoints[key] = path
        self.answer("sbatch", ["Submitted batch job 4242"])
        self.answer("squeue", [])
        self.answer("sacct", [])

    def answer(self, program: str, lines: Sequence[str]) -> None:
        text = "#!/bin/sh\n" + f'echo "{program} $*" >> {shlex.quote(str(self.log))}\n'
        text += "".join(f"printf '%s\\n' {shlex.quote(line)}\n" for line in lines)
        path = self.bin / program
        path.unlink(missing_ok=True)
        path.write_text(text, encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IEXEC)

    def calls(self, program: str) -> list[str]:
        if not self.log.exists():
            return []
        lines = self.log.read_text(encoding="utf-8").splitlines()
        return [line for line in lines if line.split()[0] == program]


@pytest.fixture
def site(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Site:
    for name in ("COPERCEIVE_SLURM_PARTITION", "COPERCEIVE_SLURM_GRES"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("COPERCEIVE_SLURM_CONSTRAINT", raising=False)
    monkeypatch.delenv("COPERCEIVE_SLURM_SCRATCH_TEMPLATE", raising=False)
    built = Site(tmp_path.resolve())
    monkeypatch.setenv("PATH", str(built.bin))
    return built


def _experiment(key: str = "default", fault: dict[str, object] | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {
        "dataset": {"id": None, "version": None, "manifest_sha256": None, "adapter": None},
        "split": {
            "name": "test",
            "scene_count": 1,
            "scene_ids": ["coop"],
            "scene_ids_sha256": scene_ids_sha256(["coop"]),
            "listing_sha256": None,
        },
        "model": {
            "plugin": "fake",
            "plugin_version": "0.0.1",
            "key": key,
            "manifest_sha256": None,
            "code": None,
        },
        "checkpoint": {"file_name": None, "sha256": None, "md5": None, "size_bytes": None},
        "config": {"base_sha256": None, "overrides": []},
        "eval": {"preset": None, "protocol": None, "config_sha256": None},
        "fault": fault,
        "seeds": {"fault": None if fault is None else fault.get("seed", 0), "model": None},
    }
    return {**body, "id": experiment_id(body)}


def _grid(site: Site, axes: Sequence[Mapping[str, object]], experiment: object = None) -> Path:
    path = site.root / "grid.yaml"
    document = {
        "format": "coperceive-experiment-grid",
        "format_version": 1,
        "experiment": _experiment() if experiment is None else experiment,
        "axes": [dict(axis) for axis in axes],
    }
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return path


MODELS = {"name": "model", "values": ["default", "a"]}
AGENTS = {"name": "max_agents", "values": [2, 3]}


def _argv(
    site: Site, grid: Path, *extra: str, manifest: Path = GRID_MANIFEST, python: str = ""
) -> list[str]:
    binds = [
        f"--bind=manifest={manifest}",
        f"--bind=scenes={site.scenes}",
        f"--bind=out={site.out}",
        f"--bind=logs={site.logs}",
        f"--bind=results={site.results}",
    ]
    if python:
        binds.append(f"--bind=python={python}")
    return [
        "experiment",
        "grid",
        str(grid),
        *binds,
        f"--run-id={GRID_ID}",
        "--slurm-partition=test-partition",
        f"--slurm-scratch-template={site.root}/scratch/$SLURM_JOB_ID",
        *extra,
    ]


def _checkpoints(site: Site, *keys: str) -> list[str]:
    return [f"--checkpoint={key}={site.checkpoints[key]}" for key in keys]


def _outcome(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, str, str]:
    try:
        main(argv)
    except SystemExit as exit_:
        code = int(cast(int, exit_.code))
    else:
        code = 0
    printed = capsys.readouterr()
    return code, printed.out, printed.err


def _slurm(site: Site) -> Path:
    return site.out / ".slurm"


def _cells(site: Site) -> list[dict[str, Any]]:
    """The cells of the grid's record: each cell's run id and values as the command wrote
    them (a cell of another model holds its own checkpoint's facts, so its id is its own)."""
    record = json.loads((site.out / f"{GRID_ID}.grid.json").read_text(encoding="utf-8"))
    return cast(list[dict[str, Any]], record["cells"])


# --- the grid file and its cells ----------------------------------------------------------


def test_the_cells_are_experiments_in_axis_order_with_their_own_ids(site: Site) -> None:
    grid = load_grid(_grid(site, [MODELS, AGENTS]))
    cells = expand(grid, GRID_ID)
    assert [cell.values for cell in cells] == [("default", 2), ("default", 3), ("a", 2), ("a", 3)]
    for cell in cells:
        experiment = cell.experiment
        assert experiment.model.key == cell.values[0]
        assert experiment.fault is not None and experiment.fault["max_agents"] == cell.values[1]
        assert experiment.seeds.fault == 0 == experiment.fault["seed"]
        assert cell.run_id == f"{GRID_ID}-{experiment.id.removeprefix('exp-')}"
        assert experiment.to_json()["id"] == experiment.id  # each cell fits the format
    assert len({cell.run_id for cell in cells}) == 4
    assert expand(load_grid(_grid(site, [MODELS, AGENTS])), GRID_ID) == cells  # deterministic
    assert grid.experiment.id == _experiment()["id"]  # the base is not changed


def test_per_agent_axes_write_the_version_2_fault_spec(site: Site) -> None:
    base = _experiment(fault={"seed": 7, "pose_noise_xy": 0.2})
    axes: list[dict[str, object]] = [
        {"name": "pose_offset_x", "agent": "uav", "values": [0, 0.5]},
        {"name": "sensor_dropout", "agent": "uav", "sensor": "radar_down", "values": [0.25]},
        {"name": "seed", "values": [7, 8]},
    ]
    cells = expand(load_grid(_grid(site, axes, base)), GRID_ID)
    faults = [cast(dict[str, Any], cell.experiment.fault) for cell in cells]
    assert [fault["agents"] for fault in faults] == [
        {"uav": {"sensor_dropout": {"radar_down": 0.25}}},
        {"uav": {"sensor_dropout": {"radar_down": 0.25}}},
        {"uav": {"pose_offset_x": 0.5, "sensor_dropout": {"radar_down": 0.25}}},
        {"uav": {"pose_offset_x": 0.5, "sensor_dropout": {"radar_down": 0.25}}},
    ]
    assert [fault["seed"] for fault in faults] == [7, 8, 7, 8]
    assert [cell.experiment.seeds.fault for cell in cells] == [7, 8, 7, 8]
    assert all(fault["pose_noise_xy"] == 0.2 and fault["format_version"] == 2 for fault in faults)


def test_a_cell_of_another_model_claims_no_hash_of_the_base_models_config(site: Site) -> None:
    body = {key: value for key, value in _experiment().items() if key != "id"}
    body["config"] = {"base_sha256": "ab" * 32, "overrides": []}
    cells = expand(load_grid(_grid(site, [MODELS], {**body, "id": experiment_id(body)})), GRID_ID)
    assert [cell.experiment.config.base_sha256 for cell in cells] == ["ab" * 32, None]
    assert all(cell.experiment.to_json()["id"] == cell.experiment.id for cell in cells)


def test_an_experiment_file_beside_the_grid_is_the_same_grid(site: Site) -> None:
    (site.root / "base.json").write_text(json.dumps(_experiment()), encoding="utf-8")
    by_file = expand(load_grid(_grid(site, [MODELS], "base.json")), GRID_ID)
    inline = expand(load_grid(_grid(site, [MODELS])), GRID_ID)
    assert by_file == inline


@pytest.mark.parametrize(
    ("axis", "message"),
    [
        ({"name": "comm_range", "values": [50, 70]}, "comm_range is not a grid axis"),
        ({"name": "fusion", "values": ["late"]}, "a fusion method is a model of the plugin"),
        ({"name": "lidar_calibration", "agent": "uav", "values": [1]}, "not a grid axis"),
        ({"name": "drop", "agent": "uav", "values": [True]}, "drop is not a grid axis"),
        ({"name": "speed", "values": [1]}, "unknown axis 'speed'"),
        ({"name": "pose_offset_x", "values": [1]}, "pose_offset_x is per agent"),
        ({"name": "max_agents", "agent": "uav", "values": [2]}, "applies to every agent"),
        ({"name": "sensor_dropout", "agent": "uav", "values": [0.5]}, "needs sensor"),
        ({"name": "pose_noise_xy", "values": [0, 0.0]}, "is given twice"),
        ({"name": "max_agents", "values": [0]}, "max_agents value 0"),
        ({"name": "packet_loss", "values": [True]}, "is not a finite number"),
        ({"name": "time_offset_ms", "agent": "uav", "values": [-5]}, "time_offset_ms must be"),
        ({"name": "model", "values": [3]}, "a model value is a model key"),
        ({"name": "model", "values": []}, "at least one value"),
        ({"name": "model", "values": ["a"], "colour": 1}, "unknown key 'colour'"),
    ],
)
def test_an_axis_the_grid_cannot_honour_is_refused_with_the_reason(
    site: Site, axis: dict[str, object], message: str
) -> None:
    with pytest.raises(ExperimentError, match="axes\\[0\\]") as error:
        load_grid(_grid(site, [axis]))
    assert message in str(error.value)


def test_a_repeated_axis_is_refused_and_zero_values_still_make_their_own_cells(
    site: Site,
) -> None:
    with pytest.raises(ExperimentError, match="the axis max_agents is given twice"):
        load_grid(_grid(site, [AGENTS, AGENTS]))
    axes: list[dict[str, object]] = [
        {"name": "pose_offset_x", "agent": "uav", "values": [0.0, 0.5]},
        {"name": "pose_offset_y", "agent": "uav", "values": [0.0, 1.0]},
    ]
    cells = expand(load_grid(_grid(site, axes)), GRID_ID)
    assert len({cell.run_id for cell in cells}) == 4
    # With every per-agent value at zero the spec has no agents block: a version 1 spec.
    assert cast(dict[str, object], cells[0].experiment.fault) == {
        "seed": 0,
        "latency_frames": None,
        "latency_ms": None,
        "packet_loss": None,
        "pose_noise_xy": None,
        "pose_noise_yaw": None,
        "max_agents": None,
        "agent_dropout": None,
    }


# --- planning one job array ---------------------------------------------------------------


def test_the_array_carries_each_cells_model_fault_and_checkpoint_in_the_task_map(
    site: Site, capsys: pytest.CaptureFixture[str]
) -> None:
    grid = _grid(site, [MODELS, AGENTS])
    argv = _argv(site, grid, *_checkpoints(site, "default", "a"), "--slurm-array-limit=2")
    code, out, err = _outcome(argv, capsys)
    assert code == 0, err
    lines = out.splitlines()
    # The limits come first, before anything was written.
    assert lines[:3] == [
        f"array job model-fake-{GRID_ID}: 4 cells, at most 2 running at once",
        "time limit per task: 00:20:00",
        "upper bound: 1.34 CPU hours (4 tasks x 00:20:00 x 1 CPU); a task that ends earlier "
        "uses less",
    ]
    run_ids = [cell["run_id"] for cell in _cells(site)]
    assert run_ids[:2] == [cell.run_id for cell in expand(load_grid(grid), GRID_ID)][:2]
    assert lines[3] == f"grid {GRID_ID}: base experiment {_experiment()['id']}, 4 cells (2 x 2)"
    assert lines[4] == f"cell 0: {run_ids[0]} model=default, max_agents=2"
    assert lines[6] == f"cell 2: {run_ids[2]} model=a, max_agents=2"
    tasks = read_array_task_map((_slurm(site) / f"{GRID_ID}.array.tasks.txt").read_text("utf-8"))
    assert [task.run_id for task in tasks] == run_ids
    assert [task.argv for task in tasks] == [
        (f"--model={key}", f"--perturb=max_agents={count},seed=0")
        for key in ("default", "a")
        for count in (2, 3)
    ]
    assert [task.checkpoint for task in tasks] == [
        str(site.checkpoints[key]) for key in ("default", "default", "a", "a")
    ]
    script = (_slurm(site) / f"{GRID_ID}.array.sbatch").read_text(encoding="utf-8")
    assert "#SBATCH --array=0-3%2" in script
    run_line = next(line for line in script.splitlines() if " -m coperceive model run " in line)
    assert "--model" not in run_line.split('"${CELL_ARGV[@]}"')[0]
    assert '--option "checkpoint=$SCRATCH/checkpoints/checkpoint/$CELL_CHECKPOINT_NAME"' in run_line
    assert 'rsync -a "$CELL_CHECKPOINT" "$SCRATCH/checkpoints/checkpoint/"' in script
    for key in ("default", "a"):  # no cell value is shell code
        assert str(site.checkpoints[key]) not in script
    assert "max_agents" not in script
    # Model a's transient artefact stays out of the copy home, as in a's own job.
    assert "--exclude='artifacts/a/scratch/***'" in script
    record = json.loads((site.out / f"{GRID_ID}.grid.json").read_text(encoding="utf-8"))
    assert record["slurm_array"]["job_id"] is None and site.calls("sbatch") == []


def test_a_grid_without_a_model_axis_keeps_the_shared_model_and_checkpoint(
    site: Site, capsys: pytest.CaptureFixture[str]
) -> None:
    grid = _grid(site, [AGENTS])
    code, _, err = _outcome(_argv(site, grid, *_checkpoints(site, "default")), capsys)
    assert code == 0, err
    task_map = (_slurm(site) / f"{GRID_ID}.array.tasks.txt").read_text(encoding="utf-8")
    assert task_map.startswith("coperceive-array-tasks 1\n")  # version 1, as a sweep's
    script = (_slurm(site) / f"{GRID_ID}.array.sbatch").read_text(encoding="utf-8")
    assert "--model default" in script and "CELL_CHECKPOINT" not in script
    assert f"rsync -a {site.checkpoints['default']} " in script


def test_a_model_axis_over_models_without_a_checkpoint_writes_a_version_1_map(
    site: Site, capsys: pytest.CaptureFixture[str]
) -> None:
    grid = _grid(site, [{"name": "model", "values": ["a"]}, AGENTS], _experiment("a"))
    code, _, err = _outcome(_argv(site, grid, manifest=TWO_MODELS), capsys)
    assert code == 0, err
    text = (_slurm(site) / f"{GRID_ID}.array.tasks.txt").read_text(encoding="utf-8")
    assert text.startswith("coperceive-array-tasks 1\n")  # no checkpoint line per task
    tasks = read_array_task_map(text)
    assert [task.argv for task in tasks] == [
        ("--model=a", f"--perturb=max_agents={count},seed=0") for count in (2, 3)
    ]
    assert all(task.checkpoint is None for task in tasks)
    script = (_slurm(site) / f"{GRID_ID}.array.sbatch").read_text(encoding="utf-8")
    run_line = next(line for line in script.splitlines() if " -m coperceive model run " in line)
    assert "--model" not in run_line.split('"${CELL_ARGV[@]}"')[0]
    assert "CELL_CHECKPOINT" not in script


def test_a_per_agent_axis_reaches_each_task_as_the_canonical_version_2_text(
    site: Site, capsys: pytest.CaptureFixture[str]
) -> None:
    grid = _grid(site, [{"name": "pose_offset_x", "agent": "uav", "values": [0, 0.5]}])
    code, _, err = _outcome(_argv(site, grid, *_checkpoints(site, "default")), capsys)
    assert code == 0, err
    tasks = read_array_task_map((_slurm(site) / f"{GRID_ID}.array.tasks.txt").read_text("utf-8"))
    cells = expand(load_grid(grid), GRID_ID)
    texts = [cast(Any, cell.experiment.fault) for cell in cells]
    assert [task.argv for task in tasks] == [
        ("--perturb=seed=0",),
        (
            '--perturb={"agents":{"uav":{"pose_offset_x":0.5}},"format":"coperceive-fault-spec",'
            '"format_version":2,"seed":0}',
        ),
    ]
    assert texts[1]["agents"] == {"uav": {"pose_offset_x": 0.5}}
    ghost = _grid(site, [{"name": "pose_offset_x", "agent": "ghost", "values": [0.5]}])
    shutil.rmtree(site.out)
    code, _, err = _outcome(_argv(site, ghost, *_checkpoints(site, "default")), capsys)
    assert code == 1 and "ghost" in err and "uav" in err  # the scene's ids are listed
    assert not site.out.exists()


def test_the_grid_record_names_every_cell_and_no_path(
    site: Site, capsys: pytest.CaptureFixture[str]
) -> None:
    grid = _grid(site, [MODELS, AGENTS])
    assert _outcome(_argv(site, grid, *_checkpoints(site, "default", "a")), capsys)[0] == 0
    text = (site.out / f"{GRID_ID}.grid.json").read_text(encoding="utf-8")
    assert str(site.root) not in text
    record = json.loads(text)
    assert record["format"] == "coperceive-experiment-grid-record"
    assert record["axes"] == [MODELS, AGENTS]
    cells = record["cells"]
    values = [["default", 2], ["default", 3], ["a", 2], ["a", 3]]
    assert [cell["values"] for cell in cells] == values
    assert cells[0]["model"] == {"key": "default", "fusion": "late", "method": "fake_late"}
    assert cells[2]["model"] == {"key": "a", "fusion": "early", "method": "fake_early"}
    # A cell of another model records the file name and size of its own checkpoint.
    size = site.checkpoints["a"].stat().st_size
    assert cells[2]["experiment"]["checkpoint"] == {
        "file_name": "a.zip",
        "sha256": None,
        "md5": None,
        "size_bytes": size,
    }
    assert record["slurm_array"]["task_map"] == f".slurm/{GRID_ID}.array.tasks.txt"


@pytest.mark.parametrize(
    ("models", "words"),
    [
        (["default", "known-answer"], "GPU requests (--gres)"),
        (["default", "b"], "staged scene files"),
    ],
)
def test_cells_one_array_cannot_carry_are_refused_and_nothing_is_written(
    site: Site, capsys: pytest.CaptureFixture[str], models: list[str], words: str
) -> None:
    grid = _grid(site, [{"name": "model", "values": models}])
    code, _, err = _outcome(_argv(site, grid, *_checkpoints(site, *models)), capsys)
    assert code == 1
    assert f"need different {words}" in err and "Split the grid" in err
    assert not site.out.exists()


def test_a_training_as_the_base_is_refused_in_the_words_of_experiment_plan(
    site: Site, capsys: pytest.CaptureFixture[str]
) -> None:
    """A grid's cells are evaluations. A base with a train block is refused before anything an
    evaluation needs (here each model's checkpoint) is asked for, with the parity case's text."""
    cases = Path(__file__).parent / "fixtures" / "plan_parity" / "train_cases.json"
    (case,) = json.loads(cases.read_text(encoding="utf-8"))["refusals"]
    body = {key: value for key, value in _experiment().items() if key != "id"}
    body["train"] = case["train"]
    grid = _grid(site, [MODELS], {**body, "id": experiment_id(body)})
    code, out, err = _outcome(_argv(site, grid, "--submit", "--yes"), capsys)
    assert (code, out, err) == (1, "", case["refused"] + "\n")
    assert not site.out.exists() and site.calls("sbatch") == []


def test_a_model_axis_needs_each_models_own_checkpoint(
    site: Site, capsys: pytest.CaptureFixture[str]
) -> None:
    grid = _grid(site, [MODELS])
    code, _, err = _outcome(_argv(site, grid, *_checkpoints(site, "default")), capsys)
    assert code == 1 and "give it with --checkpoint a=PATH" in err
    bound = f"--bind=option-checkpoint={site.checkpoints['a']}"
    code, _, err = _outcome(_argv(site, grid, bound, *_checkpoints(site, "default", "a")), capsys)
    assert code == 1 and "not --bind option-checkpoint" in err
    code, _, err = _outcome(_argv(site, grid, "--checkpoint=b=/x.zip"), capsys)
    assert code == 1 and "no cell runs model b" in err
    # Without a model axis too, one model's checkpoint is given once.
    alone = _grid(site, [AGENTS])
    code, _, err = _outcome(_argv(site, alone, bound, *_checkpoints(site, "default")), capsys)
    assert code == 1 and "both give model default's checkpoint; give it once" in err
    assert not site.out.exists()


def test_a_model_with_dependencies_cannot_be_a_task_that_chooses_its_model(
    site: Site, capsys: pytest.CaptureFixture[str]
) -> None:
    grid = _grid(site, [{"name": "model", "values": ["a", "b"]}, AGENTS], _experiment("a"))
    code, _, err = _outcome(_argv(site, grid, manifest=TWO_MODELS), capsys)
    assert code == 1 and "Model b needs other models to run first" in err
    # The warnings of the cells planned before the refusal are shown, each once.
    assert err.count("warning: the manifest of model fake a does not say") == 1


def test_a_grid_over_the_cap_or_a_limit_out_of_range_is_refused(
    site: Site, capsys: pytest.CaptureFixture[str]
) -> None:
    grid = _grid(site, [MODELS, AGENTS])
    code, _, err = _outcome(_argv(site, grid, "--max-cells=3"), capsys)
    assert code == 1 and "The grid has 4 cells (2 x 2), over the limit of 3" in err
    code, _, err = _outcome(_argv(site, grid, "--slurm-array-limit=9"), capsys)
    assert code == 1 and "--slurm-array-limit must be 1 to 8" in err
    assert not site.out.exists()


# --- submission and status ----------------------------------------------------------------


def test_submit_records_the_job_once_and_status_names_each_cell(
    site: Site, capsys: pytest.CaptureFixture[str]
) -> None:
    grid = _grid(site, [MODELS, AGENTS])
    argv = _argv(site, grid, *_checkpoints(site, "default", "a"))
    code, out, err = _outcome([*argv, "--submit", "--yes"], capsys)
    assert code == 0, err
    script = _slurm(site) / f"{GRID_ID}.array.sbatch"
    assert site.calls("sbatch") == [f"sbatch {script}"]
    assert "job 4242" in out.splitlines()
    array = json.loads((_slurm(site) / f"{GRID_ID}.array.json").read_text(encoding="utf-8"))
    record = json.loads((site.out / f"{GRID_ID}.grid.json").read_text(encoding="utf-8"))
    assert array["job_id"] == "4242" == record["slurm_array"]["job_id"]
    code, _, err = _outcome([*argv, "--submit", "--yes"], capsys)
    assert code == 1 and "already submitted as job array 4242" in err
    code, out, _ = _outcome(argv, capsys)  # the same grid keeps the submitted files
    assert code == 0 and f"kept {script}" in out
    assert "already submitted as job array 4242" in out
    assert len(site.calls("sbatch")) == 1

    site.answer("squeue", ["4242_0|RUNNING", "4242_1|PENDING"])
    site.answer("sacct", ["4242_2|COMPLETED", "4242_3|TIMEOUT"])
    status = ["experiment", "grid-status", f"--out={site.out}", f"--run-id={GRID_ID}"]
    code, out, err = _outcome(status, capsys)
    assert code == 0, err
    ids = [cell["run_id"] for cell in _cells(site)]
    assert out.splitlines() == [
        "array job 4242: 4 cells",
        f"cell 0: running {ids[0]}; model=default, max_agents=2",
        f"cell 1: pending {ids[1]}; model=default, max_agents=3",
        f"cell 2: completed {ids[2]}; model=a, max_agents=2",
        f"cell 3: failed {ids[3]} (the scheduler says TIMEOUT); model=a, max_agents=3",
        "pending 1, running 1, completed 1, failed 1",
    ]


def test_submit_without_a_terminal_or_yes_writes_and_submits_nothing(
    site: Site, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO("y\n"))
    grid = _grid(site, [AGENTS])
    argv = _argv(site, grid, *_checkpoints(site, "default"), "--submit")
    code, _, err = _outcome(argv, capsys)
    assert code == 1 and "Nothing was submitted" in err and "--yes" in err
    assert site.calls("sbatch") == [] and not site.out.exists()
    code, _, err = _outcome(_argv(site, grid, "--yes"), capsys)
    assert code == 1 and "--yes needs --submit" in err


def test_submit_never_writes_over_a_cells_run(
    site: Site, capsys: pytest.CaptureFixture[str]
) -> None:
    grid = _grid(site, [AGENTS])
    cells = expand(load_grid(grid), GRID_ID)
    (site.out / cells[1].run_id).mkdir(parents=True)
    argv = _argv(site, grid, *_checkpoints(site, "default"), "--submit", "--yes")
    code, _, err = _outcome(argv, capsys)
    assert code == 1 and f"{site.out / cells[1].run_id} exists" in err
    assert site.calls("sbatch") == []


def test_status_needs_the_grids_record(site: Site, capsys: pytest.CaptureFixture[str]) -> None:
    status = ["experiment", "grid-status", f"--out={site.out}", f"--run-id={GRID_ID}"]
    code, _, err = _outcome(status, capsys)
    assert code == 1 and "No grid record" in err


def test_status_and_a_changed_grid_name_the_grid_command_not_the_sweep(
    site: Site, capsys: pytest.CaptureFixture[str]
) -> None:
    grid = _grid(site, [AGENTS])
    argv = _argv(site, grid, *_checkpoints(site, "default"))
    assert _outcome(argv, capsys)[0] == 0
    status = ["experiment", "grid-status", f"--out={site.out}", f"--run-id={GRID_ID}"]
    code, _, err = _outcome(status, capsys)
    assert code == 1 and "was written but not submitted" in err
    assert "the same coperceive experiment grid command with --submit" in err
    assert "sweep" not in err
    assert _outcome([*argv, "--submit", "--yes"], capsys)[0] == 0
    changed = _grid(site, [{"name": "max_agents", "values": [2, 4]}])
    code, _, err = _outcome(_argv(site, changed, *_checkpoints(site, "default")), capsys)
    assert code == 1 and "the cells planned now are not the tasks" in err
    assert "sweep" not in err
    (_slurm(site) / f"{GRID_ID}.array.json").unlink()
    code, _, err = _outcome(status, capsys)
    assert code == 1 and "has no job array record" in err and "experiment grid" in err
    assert "sweep" not in err


# --- the task map, version 2 --------------------------------------------------------------

#: A checkpoint folder with a space, both quotes, ``$``, a command substitution, backticks,
#: a leading ``-`` and non-ASCII. No colon: rsync reads a colon before a slash as a host.
ODD = "-an 'odd' \"$HOME\" $(touch EXPANDED) `touch EXPANDED` ü"


def _staged_array(root: Path) -> ArrayJob:
    return ArrayJob(
        (
            ArrayTask("first", ("--model=a", "--perturb=seed=0"), f"{root}/{ODD}/-a.zip"),
            ArrayTask("second", ("--model=b",), f"{root}/{ODD}/b ü.zip"),
        ),
        limit=1,
        model_per_task=True,
        checkpoint_option="checkpoint",
    )


def _select(task_map: Path, task: str, cwd: Path) -> subprocess.CompletedProcess[bytes]:
    assert BASH is not None
    lines = [
        "set -euo pipefail",
        *array_select_lines(task_map, 2, task_map.with_name("job.json"), checkpoints=True),
        'printf \'%s\\0\' "$RUN_ID" "$CELL_CHECKPOINT" "$CELL_CHECKPOINT_NAME" "${CELL_ARGV[@]}"',
    ]
    environment = {"PATH": str(cwd / "no-programs"), "SLURM_ARRAY_TASK_ID": task}
    return subprocess.run(
        [BASH, "--noprofile", "--norc", "-c", "\n".join(lines)],
        env=environment,
        cwd=cwd,
        capture_output=True,
    )


def test_a_task_reads_its_checkpoint_as_data_whatever_its_path_holds(tmp_path: Path) -> None:
    array = _staged_array(tmp_path)
    text = array_task_map(array)
    assert text.startswith(f"{ARRAY_TASKS_HEADER_2}\n")
    assert read_array_task_map(text) == array.tasks
    task_map = tmp_path / "job.array.tasks.txt"
    task_map.write_text(text, encoding="utf-8", newline="\n")
    for index, task in enumerate(array.tasks):
        done = _select(task_map, str(index), tmp_path)
        assert done.returncode == 0, done.stderr.decode("utf-8")
        found = done.stdout[:-1].decode("utf-8").split("\0")
        assert task.checkpoint is not None
        name = task.checkpoint.rsplit("/", 1)[1]
        assert found == [task.run_id, task.checkpoint, name, *task.argv]
    assert not (tmp_path / "EXPANDED").exists()


@pytest.mark.parametrize(
    ("damage", "replacement"),
    [
        ("relative path", "relative/a.zip"),
        ("a folder", "/a/folder/"),
        ("an empty line", ""),
    ],
)
def test_a_damaged_checkpoint_line_stops_the_task_and_is_refused_by_the_reader(
    tmp_path: Path, damage: str, replacement: str
) -> None:
    array = _staged_array(tmp_path)
    first = cast(str, array.tasks[0].checkpoint)
    text = array_task_map(array).replace(f"{first}\n", f"{replacement}\n")
    task_map = tmp_path / "job.array.tasks.txt"
    task_map.write_text(text, encoding="utf-8", newline="\n")
    done = _select(task_map, "0", tmp_path)
    assert done.returncode == 1, damage
    assert b"is not what coperceive wrote" in done.stderr
    with pytest.raises(SlurmError, match="not what coperceive writes"):
        read_array_task_map(text)


@pytest.mark.parametrize(
    ("tasks", "option", "message"),
    [
        ((ArrayTask("r", ("x",), "/a.zip"),), None, "has no checkpoint option"),
        ((ArrayTask("r", ("x",)),), "checkpoint", "names no checkpoint file"),
        ((ArrayTask("r", ("x",), "a.zip"),), "checkpoint", "not an absolute file path"),
        ((ArrayTask("r", ("x",), "/a/\nb.zip"),), "checkpoint", "not an absolute file path"),
        ((ArrayTask("r", ("x",), "/a.zip"),), "Bad Option", "option names are"),
    ],
)
def test_an_array_the_version_2_map_cannot_carry_is_refused(
    tasks: tuple[ArrayTask, ...], option: str | None, message: str
) -> None:
    with pytest.raises(SlurmError, match=message):
        check_array(ArrayJob(tasks, 1, checkpoint_option=option))


@pytest.mark.parametrize(
    ("pair", "message"),
    [(("a", "it's"), "artifact names are"), (("A B", "scratch"), "model keys and option names")],
)
def test_transient_artifacts_the_copy_filter_cannot_carry_are_refused(
    pair: tuple[str, str], message: str
) -> None:
    with pytest.raises(SlurmError, match=message):
        check_array(ArrayJob((ArrayTask("r", ("x",)),), 1, transient=(pair,)))


# --- every task runs its own experiment: the whole script, under a real bash ---------------


def _run_task(site: Site, script: Path, index: int) -> subprocess.CompletedProcess[bytes]:
    """The emitted script as task ``index`` of array job 4242, as a scheduler would run it."""
    assert BASH is not None and RSYNC is not None
    tools = site.root / "tools"
    if not tools.exists():
        tools.mkdir()
        module = tools / "module"  # a stand-in, as a job of a module-loaded interpreter needs
        module.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        module.chmod(module.stat().st_mode | stat.S_IEXEC)
    environment = {
        key: value for key, value in os.environ.items() if not key.startswith("BASH_FUNC_")
    }
    environment.update(
        {
            "PATH": os.pathsep.join([str(tools), str(Path(RSYNC).parent), "/usr/bin", "/bin"]),
            "HOME": str(site.root),
            "USER": "tester",
            "PYTHONDONTWRITEBYTECODE": "1",
            "SLURM_JOB_ID": str(5000 + index),
            "SLURM_ARRAY_JOB_ID": "4242",
            "SLURM_ARRAY_TASK_ID": str(index),
        }
    )
    return subprocess.run(
        [BASH, "--noprofile", "--norc", str(script)],
        env=environment,
        cwd=site.root,
        capture_output=True,
    )


def test_each_task_runs_and_scores_its_own_model_checkpoint_and_fault(
    site: Site, capsys: pytest.CaptureFixture[str]
) -> None:
    # Model a's checkpoint sits in a folder whose name a shell would expand or split; the
    # file name is one a job script's word can carry.
    odd = site.root / ODD / "-ü.zip"
    odd.parent.mkdir()
    odd.write_bytes(b"weights of a, in an odd folder\n")
    checkpoints = {"default": site.checkpoints["default"], "a": odd}
    grid = _grid(site, [MODELS, AGENTS])
    given = [f"--checkpoint={key}={path}" for key, path in checkpoints.items()]
    argv = _argv(site, grid, *given, python=sys.executable)
    assert _outcome(argv, capsys)[0] == 0
    script = _slurm(site) / f"{GRID_ID}.array.sbatch"
    assert ODD not in script.read_text(encoding="utf-8")
    cells = _cells(site)
    for index in (0, 3):  # one cell of each model
        done = _run_task(site, script, index)
        assert done.returncode == 0, done.stderr.decode("utf-8", "replace")
        folder = site.out / str(cells[index]["run_id"])
        provenance = json.loads((folder / "run.json").read_text(encoding="utf-8"))["provenance"]
        key, count = cells[index]["values"]
        assert provenance["model"] == key
        assert provenance["perturbation"]["max_agents"] == count
        digest = hashlib.md5(checkpoints[key].read_bytes()).hexdigest()  # noqa: S324
        assert provenance["checkpoint"]["md5"] == digest
        assert list(folder.glob("*/metrics.json"))  # scored in the job
        assert not (site.root / "scratch" / str(5000 + index)).exists()
    assert not list(site.root.rglob("EXPANDED"))  # nothing of the path ran
    # Task 3 runs model a, which writes an artefact and a transient one: only the first comes
    # home, as in a's own job, though the shared script was planned from cell 0's model.
    work = site.results / "5003" / "work"
    assert [path.name for path in work.rglob("marker")] == ["marker"]
    assert not list(work.rglob("scratch"))
