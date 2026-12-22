# SPDX-License-Identifier: Apache-2.0
"""``robustness sweep --slurm`` without the array option: the per-cell scripts, their file
lists and the printed lines are pinned as text. This file uses nothing the job-array form
added, so it runs unchanged on the release before that form and passes there too."""

from __future__ import annotations

from pathlib import Path

import pytest
from coperceive.cli import main

from tests.sweep_array_support import CELLS_2X2, FIXTURES, GRID_2X2, neutral, sweep_argv, write_coop


def test_the_per_cell_form_writes_what_it_wrote_before_the_array_form(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path.resolve()
    write_coop(root)
    main(sweep_argv(root, GRID_2X2))
    printed = capsys.readouterr().out.splitlines()
    wrote = [Path(line.removeprefix("wrote ")) for line in printed[:4]]
    run_ids = [path.name.removesuffix(".sbatch") for path in wrote]
    slurm = root / "out" / ".slurm"
    assert printed == [
        *(f"wrote {slurm / f'{run_id}.sbatch'}" for run_id in run_ids),
        "emitted 4 sbatch files for 4 cells; no job submitted",
        "job specs beside the scripts: 4 of 4",
        "after the jobs copy their runs home, run the same command without --slurm",
    ]
    assert len(set(run_ids)) == 4 and all(run_id.startswith("job-") for run_id in run_ids)
    # Three files per cell (the script, its file list and its job spec) and nothing else:
    # no array script, task map or record.
    suffixes = (".sbatch", ".scenes.txt", ".job.json")
    assert sorted(path.name for path in slurm.iterdir()) == sorted(
        f"{run_id}{suffix}" for run_id in run_ids for suffix in suffixes
    )
    assert not (root / "out" / "sweep.json").exists()

    golden = (FIXTURES / "per_cell.sbatch").read_text(encoding="utf-8")
    scenes = (FIXTURES / "per_cell.scenes.txt").read_text(encoding="utf-8")
    assert golden.count("job-CELL0") > 3 and golden.count(CELLS_2X2[0]) == 1
    for index, (run_id, cell) in enumerate(zip(run_ids, CELLS_2X2, strict=True)):
        expected = golden.replace("job-CELL0", f"job-CELL{index}").replace(CELLS_2X2[0], cell)
        script = (slurm / f"{run_id}.sbatch").read_text(encoding="utf-8")
        assert neutral(script, root, run_ids) == expected, index
        assert (slurm / f"{run_id}.scenes.txt").read_text(encoding="utf-8") == scenes, index
