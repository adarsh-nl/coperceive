# SPDX-License-Identifier: Apache-2.0
# pyright: reportPrivateUsage=false, reportUnknownMemberType=false
"""``coperceive experiment fetch`` of a grid: every finished cell comes home, and each of the
others is named with its state. The cells' runs are small folders written here, the scheduler
programs are stand-ins on ``PATH``, and nothing reaches a real scheduler."""

from __future__ import annotations

import hashlib
import json
import shlex
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from tests.test_experiment_grid import (
    AGENTS,
    GRID_ID,
    GRID_MANIFEST,
    MODELS,
    Site,
    _argv,
    _cells,
    _checkpoints,
    _grid,
    _outcome,
    _slurm,
    site,  # noqa: F401  # pyright: ignore[reportUnusedImport]
)

Capture = pytest.CaptureFixture[str]


def _come_home(place: Site, index: int, **provenance: object) -> Path:
    """What task ``index`` of array 4242 copies home, in small."""
    cell = _cells(place)[index]
    run = place.out / str(cell["run_id"])
    (run / "coop").mkdir(parents=True)
    body = {
        "plugin": "fake",
        "model": cell["model"]["key"],
        "manifest_sha256": hashlib.sha256(GRID_MANIFEST.read_bytes()).hexdigest(),
        "perturbation": cell["experiment"]["fault"],
        "status": "complete",
        "completed_scenes": ["coop"],
        "slurm_job_id": str(5000 + index),
        "slurm_array": {"job_id": "4242", "task_id": index},
        **provenance,
    }
    document = {"run_id": cell["run_id"], "provenance": body}
    (run / "run.json").write_text(json.dumps(document), encoding="utf-8")
    (run / "coop" / "metrics.json").write_text(f'{{"cell": {index}}}\n', encoding="utf-8")
    pq.write_table(pa.table({"score": pa.array([index / 8.0])}), run / "coop" / "boxes.parquet")
    (run / "coop" / "points.bin").write_bytes(b"not a small file kind")
    return run


@pytest.fixture
def half(site: Site, capsys: Capture) -> Site:  # noqa: F811
    """A submitted grid of four cells: 0 completed and came home, 1 runs, 2 completed and left
    nothing, 3 failed."""
    grid = _grid(site, [MODELS, AGENTS])
    argv = _argv(site, grid, *_checkpoints(site, "default", "a"), "--submit", "--yes")
    code, _, error = _outcome(argv, capsys)
    assert code == 0, error
    site.answer("squeue", ["4242_1|RUNNING"])
    site.answer("sacct", ["4242_0|COMPLETED", "4242_2|COMPLETED", "4242_3|FAILED"])
    _come_home(site, 0)
    return site


def _all_done(place: Site) -> None:
    place.answer("squeue", [])
    place.answer("sacct", [f"4242_{index}|COMPLETED" for index in range(4)])


def _fetch(place: Site, capsys: Capture, *more: str) -> tuple[int, list[str], str]:
    home = place.root / "home"
    argv = ["experiment", "fetch", GRID_ID, "--out", str(place.out), "--to", str(home), *more]
    code, out, error = _outcome(argv, capsys)
    return code, out.splitlines(), error


def _files(folder: Path) -> dict[str, bytes]:
    return {
        path.relative_to(folder).as_posix(): path.read_bytes()
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


def test_a_half_finished_grid_is_fetched_cell_by_cell(half: Site, capsys: Capture) -> None:
    ids = [str(cell["run_id"]) for cell in _cells(half)]
    home = half.root / "home"
    code, out, error = _fetch(half, capsys)
    assert code == 1
    assert out[0] == "grid g1: job array 4242, 4 cells"
    label = "model=default, max_agents=2"
    assert out[1] == f"cell 0: fetched: {ids[0]} ({label}): 5 files to {home / ids[0]}"
    assert out[2] == "cell 0: not copied: coop/points.bin (not a result file)"
    assert out[3].startswith("cell 1: not finished: ") and "is running" in out[3]
    assert out[4].startswith("cell 2: not fetched: ") and "nothing came home" in out[4]
    assert out[5].startswith("cell 3: failed: ") and str(half.out / ids[3]) in out[5]
    assert out[6] == "fetched 1, not finished 1, failed 1, not fetched 1"
    assert "--predictions" in out[7]
    assert "1 of the 4 cells could not be fetched" in error
    # The one finished cell is there, with its record, experiment and job, and nothing else.
    assert [path.name for path in home.iterdir()] == [ids[0]]
    files = _files(home / ids[0])
    assert sorted(files) == [
        "coop/metrics.json",
        "experiment.json",
        "job.json",
        "run-record.json",
        "run.json",
    ]
    assert files["run.json"] == (half.out / ids[0] / "run.json").read_bytes()
    record = json.loads(files["run-record.json"])
    assert record["scheduler"] == {"kind": "slurm", "job_id": "5000", "array_task_id": 0}
    job = json.loads(files["job.json"])
    assert job["run_id"] == ids[0] and job["array"]["job_id"] == "4242"
    assert json.loads(files["experiment.json"]) == _cells(half)[0]["experiment"]


def test_a_repeated_fetch_adds_only_what_is_new(half: Site, capsys: Capture) -> None:
    _fetch(half, capsys)
    home = half.root / "home"
    ids = [str(cell["run_id"]) for cell in _cells(half)]
    before = _files(home)
    for index in (1, 2, 3):
        _come_home(half, index)
    _all_done(half)
    code, out, error = _fetch(half, capsys)
    assert code == 0, error
    assert out[1] == (
        f"cell 0: already there: {ids[0]} (model=default, max_agents=2): "
        f"{home / ids[0]} holds the same 5 files"
    )
    told = [line for line in out[1:9] if ": not copied: " not in line]
    assert [line.split(": ")[1] for line in told[1:]] == ["fetched"] * 3
    assert out[9] == "fetched 3, already there 1"
    after = _files(home)
    assert {name: after[name] for name in before} == before and len(after) == 20
    # A file that went missing comes back, and the boxes come when they are asked for.
    (home / ids[1] / "coop" / "metrics.json").unlink()
    code, out, error = _fetch(half, capsys, "--predictions")
    assert code == 0, error
    assert "cell 1: fetched: " in out[3] and "2 files added to the 4 in " in out[3]
    boxes = Path(ids[1]) / "coop" / "boxes.parquet"
    assert (home / boxes).read_bytes() == (half.out / boxes).read_bytes()
    assert not list(home.rglob("*.tmp")) and not list(home.rglob("points.bin"))


def test_a_changed_local_file_is_named_and_kept(half: Site, capsys: Capture) -> None:
    _fetch(half, capsys)
    cell = half.root / "home" / str(_cells(half)[0]["run_id"])
    (cell / "coop" / "metrics.json").write_text("my notes\n", encoding="utf-8")
    (cell / "run-record.json").unlink()
    before = _files(cell)
    code, out, _ = _fetch(half, capsys)
    assert code == 1
    assert "cell 0: not fetched: " in out[1] and "holds another coop/metrics.json" in out[1]
    assert "nothing of this cell was written" in out[1]
    assert _files(cell) == before


def _link_run(place: Site, run: Path) -> None:
    run.rename(place.root / "elsewhere")
    run.symlink_to(place.root / "elsewhere")


def _link_target(place: Site, run: Path) -> None:
    (place.root / "home").mkdir()
    (place.root / "outside").mkdir()
    (place.root / "home" / run.name).symlink_to(place.root / "outside")


def _link_inside_target(place: Site, run: Path) -> None:
    (place.root / "home" / run.name).mkdir(parents=True)
    (place.root / "outside").mkdir()
    (place.root / "home" / run.name / "coop").symlink_to(place.root / "outside")


@pytest.mark.parametrize("plant", [_link_run, _link_target, _link_inside_target])
def test_a_link_in_place_of_a_folder_is_followed_by_nothing(
    half: Site, capsys: Capture, plant: Callable[[Site, Path], None]
) -> None:
    run = half.out / str(_cells(half)[0]["run_id"])
    plant(half, run)
    code, out, _ = _fetch(half, capsys)
    assert code == 1 and "cell 0: not fetched: " in out[1] and "is a link" in out[1]
    outside = half.root / "outside"
    assert not outside.exists() or list(outside.iterdir()) == []
    assert not list((half.root / "home").rglob("run.json")) if (half.root / "home").exists() else 1


def test_a_link_inside_a_run_is_left_out_and_named(half: Site, capsys: Capture) -> None:
    run = half.out / str(_cells(half)[0]["run_id"])
    secret = half.root / "secret.json"
    secret.write_text('{"token": 1}', encoding="utf-8")
    (run / "linked.json").symlink_to(secret)
    _, out, _ = _fetch(half, capsys)
    assert "cell 0: fetched: " in out[1]
    assert "cell 0: not copied: linked.json (a link)" in out
    assert not (half.root / "home" / run.name / "linked.json").exists()


def test_a_cell_that_was_run_again_since_is_not_taken_for_the_arrays(
    half: Site, capsys: Capture
) -> None:
    run = half.out / str(_cells(half)[0]["run_id"])
    document = json.loads((run / "run.json").read_text(encoding="utf-8"))
    document["provenance"]["slurm_array"] = None
    (run / "run.json").write_text(json.dumps(document), encoding="utf-8")
    code, out, _ = _fetch(half, capsys)
    assert code == 1 and "was not written by task 0 of job array 4242" in out[1]
    # Run again outside Slurm: such a run.json has neither a job number nor the array's key.
    del document["provenance"]["slurm_array"]
    document["provenance"]["slurm_job_id"] = None
    (run / "run.json").write_text(json.dumps(document), encoding="utf-8")
    code, out, _ = _fetch(half, capsys)
    assert code == 1 and "was not written by task 0 of job array 4242" in out[1]


def test_a_run_that_does_not_say_what_made_it_is_fetched_without_a_task(
    half: Site, capsys: Capture
) -> None:
    """The run of an earlier coperceive: its results come home, its origin is not guessed."""
    run = half.out / str(_cells(half)[0]["run_id"])
    document = json.loads((run / "run.json").read_text(encoding="utf-8"))
    del document["provenance"]["slurm_array"]
    (run / "run.json").write_text(json.dumps(document), encoding="utf-8")
    _, out, error = _fetch(half, capsys)
    assert "cell 0: fetched: " in out[1]
    assert "warning: cell 0: " in error and "does not say whether the job array made" in error
    home = half.root / "home" / run.name
    record = json.loads((home / "run-record.json").read_text(encoding="utf-8"))
    assert record["scheduler"] == {"kind": "slurm", "job_id": "5000", "array_task_id": None}
    assert not (home / "job.json").exists()


def test_a_grid_submitted_by_hand_needs_the_job_number(
    site: Site,  # noqa: F811
    capsys: Capture,
) -> None:
    grid = _grid(site, [AGENTS])
    code, _, error = _outcome(_argv(site, grid, *_checkpoints(site, "default")), capsys)
    assert code == 0, error
    _come_home(site, 0)
    site.answer("sacct", ["4242_0|COMPLETED"])
    code, _, error = _fetch(site, capsys)
    assert code == 1 and "--job-id" in error and "the number sbatch printed" in error
    code, _, error = _fetch(site, capsys, "--job-id", "4242; id")
    assert code == 1 and "digits only" in error
    code, out, error = _fetch(site, capsys, "--job-id", "4242")
    assert code == 0, error
    assert "cell 0: fetched: " in out[1] and "cell 1: not finished: " in out[3]
    # The record does not say that its files are those of job 4242, so there is no job.json
    # until the number is in it.
    assert any("no job.json is written" in line and "no job number" in line for line in out)
    job = site.root / "home" / str(_cells(site)[0]["run_id"]) / "job.json"
    assert not job.exists()
    path = _slurm(site) / f"{GRID_ID}.array.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**record, "job_id": "4242"}), encoding="utf-8")
    code, out, error = _fetch(site, capsys)
    assert code == 0, error
    assert json.loads(job.read_text(encoding="utf-8"))["array"]["job_id"] == "4242"


def test_another_job_number_than_the_records_is_refused(half: Site, capsys: Capture) -> None:
    code, _, error = _fetch(half, capsys, "--job-id", "77")
    assert code == 1 and "the grid's record says 4242" in error
    assert not (half.root / "home").exists()


def test_what_is_no_grid_says_what_to_pass(half: Site, capsys: Capture) -> None:
    cell = str(_cells(half)[0]["run_id"])
    to = str(half.root / "my $HOME runs")
    fetch = ["experiment", "fetch", cell, "--out", str(half.out), "--to", to]
    code, _, error = _outcome(fetch, capsys)
    assert code == 1 and "are fetched together" in error
    command = shlex.split(error[error.index("coperceive experiment fetch") :])
    assert command[1:] == ["experiment", "fetch", GRID_ID, f"--out={half.out}", f"--to={to}"]
    code, _, error = _outcome(["experiment", "fetch", "other", *fetch[3:]], capsys)
    assert code == 1 and "other.submission.json" in error and "grid" in error
    code, _, error = _outcome(["experiment", "fetch", "other", *fetch[3:], "--predictions"], capsys)
    assert code == 1 and "are for a grid" in error
    into = ["experiment", "fetch", GRID_ID, "--out", str(half.out), "--to", str(half.out)]
    code, _, error = _outcome(into, capsys)
    assert code == 1 and "Choose another folder" in error


def _hostile_id(document: dict[str, Any]) -> None:
    document["cells"][0]["run_id"] = "../../etc-0123456789ab"


def _other_grid(document: dict[str, Any]) -> None:
    document["cells"][0]["run_id"] = "g2-0123456789ab"


@pytest.mark.parametrize("change", [_hostile_id, _other_grid])
def test_a_record_with_a_strange_cell_id_is_refused(
    half: Site, capsys: Capture, change: Callable[[dict[str, Any]], None]
) -> None:
    path = half.out / f"{GRID_ID}.grid.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    change(document)
    path.write_text(json.dumps(document), encoding="utf-8")
    code, _, error = _fetch(half, capsys)
    assert code == 1 and "is not a coperceive-experiment-grid-record" in error
    assert not (half.root / "home").exists()


def test_a_grid_without_kept_job_specs_is_fetched_without_them(half: Site, capsys: Capture) -> None:
    (_slurm(half) / f"{GRID_ID}.array.jobs.jsonl").unlink()
    _, out, _ = _fetch(half, capsys)
    assert "cell 0: fetched: " in out[1]
    assert any(line.startswith("note: no job.json is written for any cell") for line in out)
    cell = half.root / "home" / str(_cells(half)[0]["run_id"])
    assert not (cell / "job.json").exists() and (cell / "run-record.json").is_file()
