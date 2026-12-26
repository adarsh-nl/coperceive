# SPDX-License-Identifier: Apache-2.0
"""``robustness sweep`` over one field of a named agent's faults (version 2 of the fault spec).

The grid, its fixed cell order and its refusals; ``sweep.json`` version 2 and its schema; the
check of every scene before the first cell; both Slurm forms carrying the version 2 text of an
agent id with quotes, ``$``, backticks, spaces, a ``-`` after a space and non-ASCII letters, each
script run by a real bash; and a repeat of the same faulted sweep giving the same boxes.

The scenes are synthetic: the demo scene (``coperceive.demo.create``) with the sweep fixture
plugin, whose ``degrade`` model reports the ground truth in the pose the frame received, and
the three-agent cooperative fixture with the conformance fake. Nothing reaches a scheduler:
``PATH`` holds no program while the command runs, and no test submits.
"""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from coperceive.cli import main
from coperceive.demo import DemoScene, create
from coperceive.evaluation.schemautil import SchemaError, validate_schema
from coperceive.models.slurm import read_array_task_map
from coperceive.models.spec import load_manifest
from coperceive.repro.schema import validate_job
from coperceive.robustness.spec import AgentFaults, PerturbationSpec, load_perturbation
from coperceive.robustness.sweep import (
    SWEEP_AGENTS_VERSION,
    SweepError,
    SweepOptions,
    default_eval,
    load_grid,
    run_sweep,
)
from coperceive.viewdata import scene_directories

from tests.fault_ids import HOSTILE, write_hostile_scene
from tests.sweep_array_support import REPO, sweep_argv

SWEEP_MANIFEST = Path(__file__).parent / "fake_model_plugin" / "sweep-model.yaml"
SCHEMA = cast(
    dict[str, object],
    json.loads((REPO / "docs/spec/robustness-sweep.schema.json").read_text(encoding="utf-8")),
)
BASH = shutil.which("bash")
RSYNC = shutil.which("rsync")


@pytest.fixture(scope="module")
def demo(tmp_path_factory: pytest.TempPathFactory) -> DemoScene:
    """One demo scene for the module: world-frame boxes, agents cav-a (the ego), cav-b, rsu."""
    return create(tmp_path_factory.mktemp("demo-agent-axes") / "demo", seed=0)


@pytest.fixture
def no_programs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A ``PATH`` with no program on it while the command runs: no scheduler can be reached."""
    empty = tmp_path / "no-programs"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))


def _options(scenes: Path, out: Path, definition: str, *, cache: bool = True) -> SweepOptions:
    return SweepOptions(
        manifest=load_manifest(SWEEP_MANIFEST),
        scenes=scenes,
        out=out,
        run_id="axes",
        grid=load_grid(definition),
        evals=(default_eval(),),
        cache=cache,
    )


def _hostile_root(tmp_path: Path) -> Path:
    """``<root>/scenes/coop``: the cooperative fixture with ``uav`` called ``HOSTILE``."""
    root = tmp_path.resolve()
    write_hostile_scene(root / "scenes")
    return root


def _definition(root: Path, document: dict[str, Any]) -> Path:
    """The sweep definition as a YAML file: an id with quotes cannot be mistyped there."""
    path = root / "sweep.yaml"
    path.write_text(yaml.safe_dump(document, allow_unicode=True), encoding="utf-8")
    return path


def _frames(run_dir: Path, scene_id: str) -> list[dict[str, Any]]:
    path = run_dir / "perturbed" / scene_id / "frames.json"
    return cast(list[dict[str, Any]], json.loads(path.read_text(encoding="utf-8"))["frames"])


def _pose_x(frames: list[dict[str, Any]], agent_id: str) -> list[float]:
    """The sent world x of ``agent_id`` in every frame that holds it."""
    return [
        float(entry["pose"]["tx"])
        for frame in frames
        for entry in frame["agents"]
        if entry["agent_id"] == agent_id and entry.get("pose") is not None
    ]


def _pose_at(frames: list[dict[str, Any]], agent_id: str, time_us: int) -> float:
    """The sent world x of ``agent_id`` in the frame at ``time_us``."""
    for frame in frames:
        if frame["time_us"] == time_us:
            return _pose_x([frame], agent_id)[0]
    raise AssertionError(f"no frame at {time_us}")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# --- the grid -------------------------------------------------------------------------------


AGENT_GRID = """
seeds: [1, 0]
agents:
  rsu:
    sensor_dropout: {lidar: [0.5, 0]}
  cav-b:
    lidar_calibration:
      lidar:
        drift_per_s: {roll: [0, 0.1]}
        offset: {yaw: [0, 1], x: [0, 0.5]}
    time_offset_ms: [100, 0]
    pose_offset_x: [0, -1.5]
pose_noise_xy: [0, 0.2]
"""
REORDERED_GRID = """
pose_noise_xy: [0.2, 0]
agents:
  cav-b:
    pose_offset_x: [-1.5, 0]
    time_offset_ms: [0, 100]
    lidar_calibration:
      lidar:
        offset: {x: [0.5, 0], yaw: [1, 0]}
        drift_per_s: {roll: [0.1, 0]}
  rsu:
    sensor_dropout: {lidar: [0, 0.5]}
seeds: [0, 1]
"""


CALIBRATION = ("lidar_calibration", "lidar")


def test_an_agents_block_gives_one_axis_per_value_list_in_a_fixed_order() -> None:
    grid = load_grid(AGENT_GRID)
    assert [(axis.name, axis.agent, axis.path, axis.values) for axis in grid.axes] == [
        ("pose_noise_xy", None, (), (0, 0.2)),
        ("pose_offset_x", "cav-b", ("pose_offset_x",), (-1.5, 0.0)),
        ("time_offset_ms", "cav-b", ("time_offset_ms",), (0.0, 100.0)),
        ("lidar_calibration", "cav-b", (*CALIBRATION, "offset", "x"), (0.0, 0.5)),
        ("lidar_calibration", "cav-b", (*CALIBRATION, "offset", "yaw"), (0.0, 1.0)),
        ("lidar_calibration", "cav-b", (*CALIBRATION, "drift_per_s", "roll"), (0.0, 0.1)),
        ("sensor_dropout", "rsu", ("sensor_dropout", "lidar"), (0.0, 0.5)),
    ]
    assert [axis.unit for axis in grid.axes] == ["m", "m", "ms", "m", "deg", "deg/s", "fraction"]
    assert grid.seeds == (0, 1)
    assert grid.cell_count == 2**7 * 2
    # The same grid written in another order plans the same cells, in the same order.
    again = load_grid(REORDERED_GRID)
    assert again == grid
    assert [cell.spec.canonical() for cell in again.cells()] == [
        cell.spec.canonical() for cell in grid.cells()
    ]


def test_a_cell_is_the_fault_spec_of_its_values_and_a_zero_is_no_fault() -> None:
    grid = load_grid("pose_noise_xy: [0, 0.2]\nagents: {cav-b: {pose_offset_x: [0, 2]}}")
    cells = grid.cells()
    assert [cell.spec.canonical() for cell in cells[:1]] == ["pose_noise_xy=0,seed=0"]
    assert cells[0].spec.version == 1  # every per-agent value 0: a version 1 spec
    faults = (("cav-b", AgentFaults(pose_offset_x=2.0)),)
    offset = PerturbationSpec(pose_noise_xy=0.0, agents=faults)
    assert cells[1].spec == offset
    assert cells[1].spec.canonical() == offset.canonical()
    assert load_perturbation(cells[1].spec.canonical()) == offset
    assert cells[3].spec == replace(offset, pose_noise_xy=0.2)
    assert cells[1].values == {"pose_noise_xy": 0, '["cav-b", "pose_offset_x"]': 2.0}


@pytest.mark.parametrize(
    ("definition", "message"),
    [
        ("agents: []", "sweep key 'agents' must be a mapping"),
        ("agents: {}", "names no agent"),
        ("agents: {'': {pose_offset_x: [1]}}", "has an empty agent"),
        ("agents: {641: {pose_offset_x: [1]}}", "an agent is not text"),
        ("agents: {car: {}}", "has no fault to vary"),
        ("agents: {car: {drop: [true]}}", "drop cannot be swept"),
        ("agents: {car: {spin: [1]}}", "unknown fault 'spin'"),
        ("agents: {car: {pose_offset_x: 0.5}}", "must be a list of numbers"),
        ("agents: {car: {pose_offset_x: []}}", "has no values"),
        ("agents: {car: {pose_offset_x: [0, -0.0]}}", "repeats the value 0.0"),
        ("agents: {car: {pose_offset_x: [true]}}", "is not a number"),
        ("agents: {car: {pose_offset_x: ['1']}}", "is not a number"),
        ("agents: {car: {pose_offset_x: [.inf]}}", "finite"),
        ("agents: {car: {time_offset_ms: [-5]}}", "time_offset_ms must be >= 0"),
        ("agents: {car: {sensor_dropout: {lidar: [1.5]}}}", "sensor_dropout 'lidar'"),
        ("agents: {car: {sensor_dropout: {}}}", "has no value list"),
        ("agents: {car: {sensor_dropout: {7: [0.5]}}}", "a sensor is not text"),
        ("agents: {car: {lidar_calibration: {lidar: {tilt: {x: [1]}}}}}", "offset and drift_per_s"),
        ("agents: {car: {lidar_calibration: {lidar: {offset: {w: [1]}}}}}", "unknown key 'w'"),
        ("agents: {car: {lidar_calibration: {lidar: {}}}}", "has no value list"),
        ("agents: {car: {lidar_calibration: [1]}}", "must be a mapping"),
    ],
)
def test_a_bad_agents_block_is_refused_with_what_to_change(definition: str, message: str) -> None:
    with pytest.raises(SweepError) as caught:
        load_grid(definition)
    assert message in str(caught.value)


@pytest.mark.parametrize(
    ("key", "read_as", "not_typed"),
    [
        ("0641", "a number", "417"),
        ("1_000", "a number", "1000"),
        ("on", "true or false", "True"),
        ("null", "null", "None"),
    ],
)
def test_a_key_yaml_does_not_read_as_text_is_refused_without_echoing_what_yaml_made_of_it(
    key: str, read_as: str, not_typed: str
) -> None:
    """YAML 1.1 reads 0641 as the octal 417 and on as true: quoting what YAML made of the key
    would give another id, so the advice names neither."""
    with pytest.raises(SweepError) as caught:
        load_grid(f"agents: {{{key}: {{pose_offset_x: [1]}}}}")
    message = str(caught.value)
    assert f"an agent is not text (YAML reads it as {read_as})" in message
    assert "write the agent in quotes exactly as the scene has it" in message
    assert not_typed not in message


def test_an_agents_block_alone_is_a_grid() -> None:
    grid = load_grid("agents: {cav-b: {pose_offset_yaw: [0, 10]}}")
    assert [cell.spec.canonical() for cell in grid.cells()][0] == "seed=0"
    assert grid.has_agent_axes and grid.cell_count == 2
    assert not load_grid("pose_noise_xy: [0, 1]").has_agent_axes


# --- the sweep, sweep.json and its schema ----------------------------------------------------


def test_a_sweep_over_one_agents_pose_offset_writes_sweep_json_version_2(
    demo: DemoScene, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "out"
    grid = "pose_noise_xy: [0.0, 0.5]\nagents:\n  cav-b:\n    pose_offset_x: [0.0, 2.0]\nseeds: [0]"
    result = run_sweep(_options(demo.scenes, out, grid), progress=print)
    printed = capsys.readouterr().out
    assert '(pose_noise_xy=0, "cav-b".pose_offset_x=2, seed=0)' in printed
    document = json.loads((out / "sweep.json").read_text(encoding="utf-8"))
    validate_schema(document, SCHEMA)
    assert document["format_version"] == SWEEP_AGENTS_VERSION == 2
    assert document["grid"]["axes"] == [
        {"name": "pose_noise_xy", "unit": "m", "values": [0.0, 0.5]},
        {
            "name": "pose_offset_x",
            "unit": "m",
            "values": [0.0, 2.0],
            "agent": "cav-b",
            "path": ["pose_offset_x"],
        },
    ]
    cells = document["cells"]
    assert [cell["canonical"] for cell in cells] == [
        result.cells[index].cell.spec.canonical() for index in range(4)
    ]
    assert cells[0]["canonical"] == "pose_noise_xy=0,seed=0"
    assert cells[1]["spec"]["agents"] == {"cav-b": {"pose_offset_x": 2.0}}
    assert cells[1]["spec"]["format_version"] == 2
    assert document["aggregates"][1]["spec"]["agents"] == {"cav-b": {"pose_offset_x": 2.0}}
    assert document["aggregates"][1]["spec"]["seed"] is None

    # The offset is exactly what cav-b's frames were sent with; the ego and rsu are untouched.
    scene_id = scene_directories(demo.scenes)[0].name
    clean = _frames(out / cells[0]["run_id"], scene_id)
    moved = _frames(out / cells[1]["run_id"], scene_id)
    assert _pose_x(moved, "cav-b") == pytest.approx([x + 2.0 for x in _pose_x(clean, "cav-b")])
    assert _pose_x(clean, "cav-a") == _pose_x(moved, "cav-a")
    assert _pose_x(clean, "rsu") == _pose_x(moved, "rsu")

    def headline(cell: dict[str, Any]) -> float:
        return float(cell["eval"]["default"]["mAP_display"]["value"])

    assert headline(cells[1]) < headline(cells[0])  # boxes reported in a pose 2 m off
    charts = {(chart["axis"], chart.get("agent")): chart for chart in document["charts"]}
    offset_chart = charts[("pose_offset_x", "cav-b")]
    assert offset_chart["path"] == ["pose_offset_x"] and offset_chart["unit"] == "m"
    assert [point["value"] for point in offset_chart["points"]] == [0.0, 2.0]
    assert offset_chart["points"][1]["mean"] == headline(cells[1])
    assert "agent" not in charts[("pose_noise_xy", None)]


def test_a_sweep_without_an_agents_block_stays_version_1(demo: DemoScene, tmp_path: Path) -> None:
    result = run_sweep(_options(demo.scenes, tmp_path / "out", "pose_noise_xy: [0.0]"))
    assert result.document["format_version"] == 1
    assert "agent" not in cast(Any, result.document)["grid"]["axes"][0]


def test_the_schema_keeps_agents_out_of_version_1_and_names_a_bad_axis(
    demo: DemoScene, tmp_path: Path
) -> None:
    grid = "agents: {cav-b: {pose_offset_x: [0.0, 1.0]}}"
    document = cast(dict[str, Any], run_sweep(_options(demo.scenes, tmp_path, grid)).document)
    validate_schema(document, SCHEMA)
    as_version_1 = json.loads(json.dumps({**document, "format_version": 1}))
    with pytest.raises(SchemaError, match="agent is not allowed here"):
        validate_schema(as_version_1, SCHEMA)
    unknown = json.loads(json.dumps(document))
    unknown["grid"]["axes"][0]["name"] = "pose_noise_xy"  # a version 1 name with an agent
    with pytest.raises(SchemaError, match="pose_noise_xy"):
        validate_schema(unknown, SCHEMA)
    no_path = json.loads(json.dumps(document))
    del no_path["grid"]["axes"][0]["path"]
    with pytest.raises(SchemaError, match="agent needs path"):
        validate_schema(no_path, SCHEMA)
    half = json.loads(json.dumps(document))
    del half["cells"][1]["spec"]["format_version"]
    with pytest.raises(SchemaError, match="agents needs format_version"):
        validate_schema(half, SCHEMA)
    format_only = json.loads(json.dumps(document))
    spec = format_only["cells"][1]["spec"]
    del spec["format_version"], spec["agents"]
    with pytest.raises(SchemaError, match="format needs format_version"):
        validate_schema(format_only, SCHEMA)
    # A version 1 axis or chart keeps the units of version 1: the drift units are per-agent.
    drift_axis = json.loads(json.dumps(document))
    drift_axis["grid"]["axes"][0] = {"name": "pose_noise_xy", "unit": "m/s", "values": [0.0]}
    with pytest.raises(SchemaError, match="'m/s' is not one of"):
        validate_schema(drift_axis, SCHEMA)
    drift_chart = json.loads(json.dumps(document))
    chart = drift_chart["charts"][0]
    del chart["agent"], chart["path"]
    chart.update(axis="pose_noise_yaw", unit="deg/s")
    with pytest.raises(SchemaError, match="'deg/s' is not one of"):
        validate_schema(drift_chart, SCHEMA)


def test_every_scene_is_checked_before_the_first_cell_runs(demo: DemoScene, tmp_path: Path) -> None:
    """Cell 0 has the value 0 and no per-agent block: without the check up front it would run
    before cell 1 found that the scene has no such agent. An axis whose only value is 0 is in
    no cell's spec at all, and is checked all the same."""
    out = tmp_path / "out"
    for definition, message in (
        ("agents: {plane: {pose_offset_x: [0, 1]}}", "names agent 'plane', but scene"),
        ("agents: {cav-a: {pose_offset_x: [0, 1]}}", "'cav-a' is the ego of scene"),
        ("agents: {cav-b: {sensor_dropout: {radar: [0, 1]}}}", "names sensor 'radar'"),
        ("agents: {plane: {pose_offset_x: [0]}}", "names agent 'plane', but scene"),
        ("agents: {cav-a: {time_offset_ms: [0]}}", "'cav-a' is the ego of scene"),
        ("agents: {cav-b: {sensor_dropout: {radar: [0]}}}", "names sensor 'radar'"),
        ("agents: {cav-b: {lidar_calibration: {radar: {offset: {yaw: [0]}}}}}", "'radar'"),
    ):
        with pytest.raises(SweepError) as caught:
            run_sweep(_options(demo.scenes, out, definition))
        assert str(caught.value).startswith("Nothing was run. ")
        assert message in str(caught.value)
        assert not out.exists()


def test_the_same_faulted_sweep_gives_the_same_boxes_again(demo: DemoScene, tmp_path: Path) -> None:
    """A repeat of one faulted run, the model run again (no cache): the same boxes, byte for
    byte, the same frames and the same sweep.json. The spec draws pose noise and sensor
    dropout and sets a fixed offset and a time offset, so every kind of fault is repeated."""
    grid = (
        "pose_noise_xy: [0.5]\nseeds: [3]\nagents:\n  cav-b:\n    pose_offset_x: [1.5]\n"
        "    time_offset_ms: [100]\n    sensor_dropout: {lidar: [0.5]}"
    )
    first = run_sweep(_options(demo.scenes, tmp_path / "a", grid, cache=False))
    second = run_sweep(_options(demo.scenes, tmp_path / "b", grid, cache=False))
    run_id = first.cells[0].run_id
    assert second.cells[0].run_id == run_id
    for result in (first, second):
        report = result.cells[0].report
        assert report.cache_hits == 0 and report.completed  # the model ran both times
    scenes = [path.name for path in scene_directories(demo.scenes)]
    for scene_id in scenes:
        boxes_a = tmp_path / "a" / run_id / scene_id / "boxes.parquet"
        boxes_b = tmp_path / "b" / run_id / scene_id / "boxes.parquet"
        assert _sha256(boxes_a) == _sha256(boxes_b)
        frames = Path("perturbed") / scene_id / "frames.json"
        assert (tmp_path / "a" / run_id / frames).read_bytes() == (
            tmp_path / "b" / run_id / frames
        ).read_bytes()
    assert first.path.read_bytes() == second.path.read_bytes()
    # The faults changed the boxes: a clean sweep's cell has other ones.
    clean = run_sweep(_options(demo.scenes, tmp_path / "c", "pose_noise_xy: [0]", cache=False))
    clean_boxes = tmp_path / "c" / clean.cells[0].run_id / scenes[0] / "boxes.parquet"
    assert _sha256(clean_boxes) != _sha256(tmp_path / "a" / run_id / scenes[0] / "boxes.parquet")


# --- both Slurm forms, run by a real bash ----------------------------------------------------


def _run_job(root: Path, script: Path, job_id: int, task: int | None = None) -> None:
    """Run an emitted script as a scheduler would: a real bash with the job's variables, the
    system's own programs and a stand-in ``module``. The script calls no scheduler program."""
    assert BASH is not None and RSYNC is not None
    tools = root / "tools"
    if not tools.exists():
        tools.mkdir()
        module = tools / "module"
        module.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        module.chmod(module.stat().st_mode | stat.S_IEXEC)
    environment = {
        key: value for key, value in os.environ.items() if not key.startswith("BASH_FUNC_")
    }
    environment.update(
        {
            "PATH": os.pathsep.join([str(tools), str(Path(RSYNC).parent), "/usr/bin", "/bin"]),
            "HOME": str(root),
            "USER": "tester",
            "PYTHONDONTWRITEBYTECODE": "1",
            "SLURM_JOB_ID": str(job_id),
        }
    )
    if task is not None:
        environment.update({"SLURM_ARRAY_JOB_ID": str(job_id), "SLURM_ARRAY_TASK_ID": str(task)})
    done = subprocess.run(
        [BASH, "--noprofile", "--norc", str(script)], env=environment, cwd=root, capture_output=True
    )
    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")


def _model_run_words(script: Path) -> list[str]:
    """The ``model run`` line of a job script as a POSIX shell splits it (shlex)."""
    text = script.read_text(encoding="utf-8")
    lines = [line for line in text.splitlines() if " -m coperceive model run " in line]
    assert len(lines) == 1
    return shlex.split(lines[0])


def _hostile_grid(root: Path) -> tuple[Path, list[str]]:
    definition = _definition(root, {"agents": {HOSTILE: {"pose_offset_x": [0.0, 2.0]}}})
    texts = [cell.spec.canonical() for cell in load_grid(definition.read_text("utf-8")).cells()]
    assert texts[0] == "seed=0" and texts[1].startswith('{"agents":{"uav \\"2\\" it\'s $HOME')
    assert "\\u00fc \\u65e5\\u672c" in texts[1] and texts[1].isascii()
    return definition, texts


def _check_the_run(root: Path, run_id: str, text: str) -> None:
    """The run the job brought home was faulted with exactly ``text``, around the right ego."""
    run = json.loads((root / "out" / run_id / "run.json").read_text(encoding="utf-8"))
    spec = load_perturbation(text)
    assert run["provenance"]["perturbation"] == spec.to_json()
    assert list(run["provenance"]["perturbation"]["agents"]) == [HOSTILE]
    frames = _frames(root / "out" / run_id, "coop")
    assert _pose_at(frames, HOSTILE, 100_000) == pytest.approx(12.0)  # (10, 5, 25), +2 m on x
    assert _pose_at(frames, "vehicle", 100_000) == 10.0  # the ego is never faulted
    assert not list(root.rglob("EXPANDED")) and not (REPO / "EXPANDED").exists()


@pytest.mark.usefixtures("no_programs")
def test_one_script_per_cell_passes_the_version_2_text_as_one_word(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _hostile_root(tmp_path)
    definition, texts = _hostile_grid(root)
    main(sweep_argv(root, str(definition), python=sys.executable))
    printed = capsys.readouterr().out
    assert "job specs beside the scripts: 2 of 2" in printed  # the escaped text fits
    slurm = root / "out" / ".slurm"
    specs = {
        path.name.removesuffix(".job.json"): json.loads(path.read_text(encoding="utf-8"))
        for path in slurm.glob("*.job.json")
    }
    assert sorted(job["perturbation"] for job in specs.values()) == sorted(texts)
    run_id = next(run_id for run_id, job in specs.items() if job["perturbation"] == texts[1])
    assert validate_job(specs[run_id]) == []
    words = _model_run_words(slurm / f"{run_id}.sbatch")
    assert words[words.index("--perturb") + 1] == texts[1]
    _run_job(root, slurm / f"{run_id}.sbatch", 5151)
    _check_the_run(root, run_id, texts[1])


@pytest.mark.usefixtures("no_programs")
def test_a_job_array_task_reads_the_version_2_text_as_one_argument(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _hostile_root(tmp_path)
    definition, texts = _hostile_grid(root)
    main(sweep_argv(root, str(definition), "--slurm-array", python=sys.executable))
    capsys.readouterr()
    slurm = root / "out" / ".slurm"
    tasks = read_array_task_map((slurm / "job.array.tasks.txt").read_text(encoding="utf-8"))
    assert [task.argv for task in tasks] == [(f"--perturb={text}",) for text in texts]
    _run_job(root, slurm / "job.array.sbatch", 6262, task=1)
    _check_the_run(root, tasks[1].run_id, texts[1])


@pytest.mark.usefixtures("no_programs")
def test_a_bad_agent_writes_no_script_for_any_cell(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Cell 0 (value 0) has no per-agent block, and an axis whose only value is 0 is in no
    cell's spec: the axes are checked before a script is written."""
    root = _hostile_root(tmp_path)
    for values in ([0.0, 1.0], [0.0]):
        definition = _definition(root, {"agents": {"plane": {"pose_offset_x": values}}})
        for extra in ((), ("--slurm-array",)):
            with pytest.raises(SystemExit) as caught:
                main(sweep_argv(root, str(definition), *extra, python=sys.executable))
            assert caught.value.code == 1
            err = capsys.readouterr().err
            assert "No script was written. " in err
            assert "names agent 'plane', but scene 'coop'" in err
            assert not (root / "out").exists()
