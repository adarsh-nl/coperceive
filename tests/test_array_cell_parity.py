# SPDX-License-Identifier: Apache-2.0
# pyright: reportPrivateUsage=false
"""Rerun parity of one task of a job array, held on both sides.

For each cell of ``tests/fixtures/plan_parity/array_cell_cases.json`` the job array it was a
task of is planned here with the command line (a robustness sweep, an experiment grid), over a
case of ``cases.json``. The job spec the array keeps for the task must be the case's with the
fixture's changes, a capsule of it is run again with ``coperceive repro rerun``, and that
script must be the app's up to ``allowed_differences.json``. The app's side is
``src-tauri/tests/plan_parity.rs``, which runs the same job spec again in the app.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml
from coperceive.cli import main
from coperceive.models import experiment_grid
from coperceive.models.array_jobs import read_array_cells, task_job
from coperceive.models.batch import RunOptions

from tests import test_plan_parity as parity
from tests.test_plan_parity import (
    CASES,
    LEDGER,
    PARITY,
    _app_script,
    _applies,
    _case,
    _code_root,
    _entry_matches,
    _fixture_repair_installed,
    _logical,
    _one_sided_lines,
    _parse,
    _run_line,
)
from tests.test_repro_rerun_parity import (
    _app_column,
    _app_jobs,
    _binds,
    _capsule_of,
    _plan_case,
    _rerun,
    fixed_runtime_markers,  # noqa: F401  # pyright: ignore[reportUnusedImport]
)

CELLS: list[dict[str, Any]] = json.loads(
    (PARITY / "array_cell_cases.json").read_text(encoding="utf-8")
)["cells"]
PLAN_ID = str(CASES["run_id"])


def _array_argv(cell: dict[str, Any], given: list[str], folder: Path) -> list[str]:
    """The command that plans the cell's array, from ``given``, the command that plans its
    case as one job: the same paths and Slurm flags."""
    array_id = str(cell["array"]["run_id"])
    words = [array_id if word == PLAN_ID else word for word in given]
    if cell["array"]["kind"] == "sweep":
        assert words[:2] == ["model", "run"]
        own = cell.get("array_words", [])
        return ["robustness", "sweep", cell["definition"], *words[2:], *own, "--slurm-array"]
    assert words[:2] == ["experiment", "plan"]
    experiment: dict[str, Any] = json.loads(Path(words[2]).read_text(encoding="utf-8"))
    experiment["model"]["key"] = cell["base_model"]
    experiment["config"]["overrides"] = cell["config_overrides"]
    grid = folder / "grid.yaml"
    document = {
        "format": "coperceive-experiment-grid",
        "format_version": 1,
        "experiment": experiment,
        "axes": cell["axes"],
    }
    grid.write_text(yaml.safe_dump(document), encoding="utf-8")
    bound = "--bind=option-checkpoint="
    (checkpoint,) = [word.removeprefix(bound) for word in words if word.startswith(bound)]
    first = folder / "first-model" / Path(checkpoint).name
    first.parent.mkdir()
    shutil.copyfile(checkpoint, first)
    rest = [word for word in words[3:] if not word.startswith(bound)]
    files = [f"--checkpoint={cell['base_model']}={first}"]
    files.append(f"--checkpoint={cell['axes'][0]['values'][1]}={checkpoint}")
    options = [f"--option={option}" for option in cell["options"]]
    return ["experiment", "grid", str(grid), *rest, *files, *options]


def _unchecked(*_: object) -> None:
    return None


@pytest.mark.parametrize("cell", CELLS, ids=[str(cell["name"]) for cell in CELLS])
def test_a_cells_capsule_is_run_again_as_the_same_single_job_on_both_sides(
    cell: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name, array = str(cell["case"]), cell["array"]
    case = _case(name)
    if "extra_agent" in cell:
        case = {**case, "extra_agent": cell["extra_agent"]}
    given: list[list[str]] = []

    def recording(argv: list[str]) -> None:
        given.append(argv)
        main(argv)

    monkeypatch.setattr(parity, "main", recording)
    # The check of the overrides against the checkpoint's own config runs the plugin's
    # interpreter on a real archive; the job is planned the same way without it.
    monkeypatch.setattr(experiment_grid, "_checked_model", _unchecked)
    _, planned, _, folder = _plan_case(case, tmp_path, monkeypatch)
    with _fixture_repair_installed():
        main(_array_argv(cell, given[0], tmp_path))

    # The job spec the array keeps for the task is the case's, with the fixture's changes.
    out = Path(planned["out_root"])
    planned_cell = read_array_cells(out, str(array["run_id"]))[int(array["task_index"])]
    job = task_job(planned_cell, array["job_id"])
    assert job is not None, planned_cell.note
    expected = json.loads(json.dumps(_app_jobs()[name]).replace(PLAN_ID, cell["run_id"]))
    expected |= {**cell["job"], "array": array}
    held = json.loads(json.dumps(_app_column(job)).replace(planned_cell.run_id, cell["run_id"]))
    held["array"]["script_sha256"] = array["script_sha256"]
    assert held == expected

    # The CLI's rerun of a capsule of the task is the single job of the case's app script.
    shutil.copyfile(
        folder / f"{array['run_id']}.array.scenes.txt", folder / f"{planned_cell.run_id}.scenes.txt"
    )
    options: RunOptions = planned["options"]
    capsule_path = tmp_path / "capsule.json"
    capsule_path.write_text(
        json.dumps(_capsule_of(job, folder, options.options["checkpoint"])), encoding="utf-8"
    )
    script = _rerun(capsule_path, _binds(job, planned)).replace(
        f"{planned_cell.run_id}-rerun-1", PLAN_ID
    )
    assert "#SBATCH --array" not in script and planned_cell.run_id not in script
    line = cell["app_run_line"]
    assert _app_script(name).count(line["from"]) == 1
    app = _app_script(name).replace(line["from"], line["to"])
    again = _logical(script, tmp_path, _code_root(case))
    entries = [entry for entry in LEDGER["lines"] if _applies(entry, name)]
    unlisted = [
        f"  {side}: {text}"
        for side, text in _one_sided_lines(again, app)
        if not any(_entry_matches(entry, side, text) for entry in entries)
    ]
    assert not unlisted, "rerun lines not in allowed_differences.json:\n" + "\n".join(unlisted)

    # The model command, field by field.
    root, checkpoint = str(case["root"]), str(case["checkpoint"])
    staged = {
        "$SCRATCH/scenes": f"{root}/scenes",
        "$SCRATCH/out": "<SCRATCH>/out",
        "$SCRATCH/work": "<SCRATCH>/work",
        "$STAGING": "0",
        "$RUN_ID": PLAN_ID,
        f"$SCRATCH/checkpoints/checkpoint/{Path(checkpoint).name}": checkpoint,
    }
    _, _, ns_cli = _parse(_run_line(again), staged)
    _, _, ns_app = _parse(_run_line(app), {"$SCRATCH_DIR/work": "<SCRATCH>/work"})
    excused = set(LEDGER["argv_fields"])
    cli_fields = {key: value for key, value in vars(ns_cli).items() if key not in excused}
    app_fields = {key: value for key, value in vars(ns_app).items() if key not in excused}
    assert cli_fields == app_fields
    assert ns_cli.perturb == expected["perturbation"] and ns_cli.model == expected["model"]
