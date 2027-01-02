# SPDX-License-Identifier: Apache-2.0
"""``coperceive experiment grid-scores``: the finished cells' scores in one file.

The grid is planned by ``experiment grid``; its cells are then run and scored here by the
command each task runs (``model run --evaluate`` with the task's own arguments), on a
synthetic scene with the fake plugin. Nothing reaches a scheduler.
"""

from __future__ import annotations

import json
from functools import partial
from pathlib import Path
from typing import Any, cast

import pytest
from coperceive.cli import main
from coperceive.code_state import CodeState
from coperceive.evaluation.config import DEFAULT_CONFIG, config_json
from coperceive.models import batch, cache
from coperceive.models.experiment_grid import GridRecordCell
from coperceive.models.experiment_grid_scores import CellScores, scores_document, scores_path
from coperceive.models.slurm import ArrayTask, read_array_task_map

from tests.test_experiment_grid import GRID_MANIFEST, Site

FIXTURES = Path(__file__).resolve().parent / "fixtures"
CASE: dict[str, Any] = json.loads(
    (FIXTURES / "plan_parity" / "grid_array_cases.json").read_text(encoding="utf-8")
)["cases"][1]
RUN = "grid-1790000001"


class Grid:
    """A planned grid of two models by two pose-noise values, and what its tasks run."""

    def __init__(self, root: Path) -> None:
        self.site = Site(root)
        (self.site.root / "grid.yaml").write_text(CASE["grid_yaml"], encoding="utf-8")
        words = ["experiment", "grid", str(self.site.root / "grid.yaml"), "--run-id", RUN]
        for name, path in (
            ("manifest", GRID_MANIFEST),
            ("scenes", self.site.scenes),
            ("out", self.site.out),
            ("logs", self.site.logs),
            ("results", self.site.results),
        ):
            words += ["--bind", f"{name}={path}"]
        for key in ("a", "default"):
            words += ["--checkpoint", f"{key}={self.site.checkpoints[key]}"]
        words += ["--slurm-partition", "test-partition"]
        words += ["--slurm-scratch-template", f"{root}/scratch/$SLURM_JOB_ID"]
        assert _code(words) == 0
        task_map = self.site.out / ".slurm" / f"{RUN}.array.tasks.txt"
        self.tasks: tuple[ArrayTask, ...] = tuple(
            read_array_task_map(task_map.read_text(encoding="utf-8"))
        )

    def run(self, index: int, *extra: str) -> None:
        """What task ``index`` runs and scores, without the job around it."""
        task = self.tasks[index]
        words = ["model", "run", "--manifest", str(GRID_MANIFEST), "--run-id", task.run_id]
        words += ["--scenes", str(self.site.scenes), "--out", str(self.site.out), *task.argv]
        words += ["--option", f"checkpoint={task.checkpoint}", "--evaluate", *extra]
        assert _code(words) == 0

    def folder(self, index: int) -> Path:
        return self.site.out / self.tasks[index].run_id

    def scores(self, capsys: pytest.CaptureFixture[str]) -> tuple[int, str, str]:
        capsys.readouterr()
        words = ["experiment", "grid-scores", "--out", str(self.site.out), "--run-id", RUN]
        code = _code(words)
        printed = capsys.readouterr()
        return code, printed.out, printed.err

    def document(self) -> dict[str, Any]:
        text = scores_path(self.site.out, RUN).read_text(encoding="utf-8")
        return cast(dict[str, Any], json.loads(text))


def _code(words: list[str]) -> int:
    try:
        main(words)
    except SystemExit as stopped:
        return int(cast(int, stopped.code or 0))
    return 0


@pytest.fixture
def grid(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Grid:
    for name in ("PARTITION", "GRES", "CONSTRAINT", "SCRATCH_TEMPLATE"):
        monkeypatch.delenv(f"COPERCEIVE_SLURM_{name}", raising=False)
    root = tmp_path.resolve()
    monkeypatch.setenv("PATH", str(root / "bin"))
    return Grid(root)


def _reported(grid: Grid, index: int, capsys: pytest.CaptureFixture[str]) -> dict[str, str]:
    """The numbers ``eval report`` prints for the cell: its line over every scene."""
    capsys.readouterr()
    words = ["eval", "report", grid.tasks[index].run_id, "--root", str(grid.site.scenes)]
    main([*words, "--predictions", str(grid.site.out)])
    table = [
        [cell.strip() for cell in line.strip("|").split("|")]
        for line in capsys.readouterr().out.splitlines()
        if line.startswith("|")
    ]
    row = next(line for line in table if line[:3] == ["all", "", ""])
    return {name.replace(" (BEV)", ""): value for name, value in zip(table[0], row, strict=True)}


def test_the_scores_are_the_ones_eval_report_prints_and_missing_cells_say_why(
    grid: Grid, capsys: pytest.CaptureFixture[str]
) -> None:
    grid.run(0)
    grid.run(3)
    code, out, err = grid.scores(capsys)
    assert code == 0, err
    lines = out.splitlines()
    assert lines[0].startswith(f"cell 0: {grid.tasks[0].run_id} mAP@0.5 all ")
    assert lines[0].endswith("; model=a, pose_noise_xy=0.0, seed=0")
    label = "model=a, pose_noise_xy=0.5, seed=0"
    assert lines[1] == f"cell 1: {grid.tasks[1].run_id} not scored, it has no run yet; {label}"
    assert lines[4] == f"wrote {scores_path(grid.site.out, RUN)}: scores of 2 of 4 cells"

    document = grid.document()
    assert [cell["run_id"] for cell in document["cells"]] == [task.run_id for task in grid.tasks]
    reasons = [None, "it has no run yet", "it has no run yet", None]
    assert [cell["reason"] for cell in document["cells"]] == reasons
    (config,) = document["eval"]
    assert (config["name"], config["path"], document["preset"]) == ("default", None, None)
    for index in (0, 3):
        numbers = document["cells"][index]["eval"]["default"]["mAP"]
        assert list(numbers) == ["mAP@0.5 all", "mAP@0.7 all"]
        reported = _reported(grid, index, capsys)
        for name, value in numbers.items():
            assert reported[name] == ("n/a" if value is None else f"{value:.3f}")
    assert document["cells"][0]["eval"]["default"]["mAP"]["mAP@0.5 all"] is not None

    # Later, with one more cell: the file is written again and holds three.
    grid.run(1)
    assert grid.scores(capsys)[1].splitlines()[-1].endswith("scores of 3 of 4 cells")


def test_each_cell_records_the_coperceive_commit_that_ran_it(
    grid: Grid, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The commit of the task, as for any other run. Two tasks of one array can differ, when the
    checkout is updated between them; their scores still stand in one file."""
    for index, commit in ((0, "c3" * 20), (3, "d4" * 20)):
        for module in (batch, cache):
            monkeypatch.setattr(module, "running_code", partial(CodeState, commit, False))
        grid.run(index)
        run = json.loads((grid.folder(index) / "run.json").read_text(encoding="utf-8"))
        recorded = run["provenance"]
        assert (recorded["coperceive_commit"], recorded["coperceive_changed"]) == (commit, False)
    code, out, err = grid.scores(capsys)
    assert code == 0, err
    assert out.splitlines()[-1].endswith("scores of 2 of 4 cells")


def test_a_cell_whose_run_is_not_whole_has_a_reason_and_no_number(
    grid: Grid, capsys: pytest.CaptureFixture[str]
) -> None:
    for index in range(4):
        grid.run(index)
    # 1: still copying home, the scene's results are not there yet. 2: never scored.
    (grid.folder(1) / "coop" / "metrics.json").unlink()
    (grid.folder(2) / "evaluation.json").unlink()
    # 3: its scoring skipped a scene the model wrote no boxes for.
    record_path = grid.folder(3) / "evaluation.json"
    record = json.loads(record_path.read_text(encoding="utf-8"))
    record["skipped"] = ["other"]
    record_path.write_text(json.dumps(record), encoding="utf-8")
    code, _, err = grid.scores(capsys)
    assert code == 0, err
    cells = grid.document()["cells"]
    assert [cell["reason"] for cell in cells] == [
        None,
        "the results of its scenes are not all in the run folder",
        "its run is not scored",
        "its run has no boxes for 1 of its scenes",
    ]
    assert [bool(cell["eval"]) for cell in cells] == [True, False, False, False]

    # A failed evaluation, and a file that is not JSON.
    record_path.write_text(json.dumps({**record, "status": "errors"}), encoding="utf-8")
    (grid.folder(2) / "evaluation.json").write_text("{\n", encoding="utf-8")
    assert grid.scores(capsys)[0] == 0
    cells = grid.document()["cells"]
    assert cells[3]["reason"] == "its evaluation ended with status errors"
    assert cells[2]["reason"].startswith("its results cannot be read: ")
    assert "\n" not in cells[2]["reason"]


def test_a_cell_keeps_its_scores_when_it_is_scored_again_by_mistake(
    grid: Grid, capsys: pytest.CaptureFixture[str]
) -> None:
    grid.run(0)
    assert grid.scores(capsys)[0] == 0
    before = grid.document()
    words = ["eval", "run", grid.tasks[0].run_id, "--root", str(grid.site.scenes)]
    assert _code([*words, "--predictions", str(grid.site.out), "--preset", "nope-v1"]) == 1
    code, _, err = grid.scores(capsys)
    assert code == 0, err
    assert grid.document() == before


def test_a_reason_that_quotes_a_file_is_one_short_line_of_printable_text(
    grid: Grid, capsys: pytest.CaptureFixture[str]
) -> None:
    """The app refuses a file with other characters in a reason, and with it every score."""
    grid.run(0)
    grid.run(1)
    record_path = grid.folder(1) / "evaluation.json"
    record = json.loads(record_path.read_text(encoding="utf-8"))
    for status, shown in (
        ("x\u001b[31m", "x?[31m"),
        ("a\nb\u202ec\u0000", "a b?c?"),
        ("y" * 5000, "y" * 5000),
    ):
        record_path.write_text(json.dumps({**record, "status": status}), encoding="utf-8")
        code, out, err = grid.scores(capsys)
        assert code == 0, err
        assert len(out.splitlines()) == 5 and "\u001b" not in out
        cells = grid.document()["cells"]
        assert cells[1]["reason"] == f"its evaluation ended with status {shown}"[:400]
        assert cells[1]["eval"] == {}
        assert cells[0]["reason"] is None
        assert cells[0]["eval"]["default"]["mAP"]["mAP@0.5 all"] is not None


def test_nothing_is_written_without_a_scored_cell_or_with_two_configs(
    grid: Grid, capsys: pytest.CaptureFixture[str]
) -> None:
    path = scores_path(grid.site.out, RUN)
    code, _, err = grid.scores(capsys)
    assert code == 1 and "No cell of the grid 'grid-1790000001' has scores yet" in err
    assert "experiment grid-status" in err and not path.exists()

    grid.run(0)
    grid.run(1, "--protocol", "legacy")
    code, _, err = grid.scores(capsys)
    assert code == 1 and "Cells 0 and 1 were scored under different evaluation configs" in err
    assert not path.exists()


def test_the_document_is_the_one_the_app_reads() -> None:
    """The committed file is the app's test input (src-tauri/src/sweep_grid.rs)."""
    cells = [
        CellScores(
            GridRecordCell(run_id, "", None, {}),
            reason,
            {"mAP@0.5 all": 0.7123456789012345, "mAP@0.7 all": None} if reason is None else {},
            config_json(DEFAULT_CONFIG) if reason is None else {},
        )
        for run_id, reason in (
            ("grid-1790000000-0123456789ab", None),
            ("grid-1790000000-abcdef012345", "it has no run yet"),
        )
    ]
    committed = json.loads(
        (FIXTURES / "sweep_scores" / "grid_scores.json").read_text(encoding="utf-8")
    )
    assert scores_document("grid-1790000000", cells) == committed
