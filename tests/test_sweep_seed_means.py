# SPDX-License-Identifier: Apache-2.0
"""The means over seeds that the desktop app's chart of a sweep is held to.

``web/src/desktop/sweepLines.test.ts`` compares the chart's points with the ``aggregates`` of
``tests/fixtures/sweep_scores/seed_means.json``. This test holds those to the function that
writes them into ``sweep.json``, so the app and the file cannot come to differ unseen.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

from coperceive.robustness import sweep

MEANS: dict[str, Any] = json.loads(
    (Path(__file__).parent / "fixtures" / "sweep_scores" / "seed_means.json").read_text(
        encoding="utf-8"
    )
)


def test_the_means_the_chart_is_held_to_are_the_ones_a_sweep_writes() -> None:
    scores: dict[str, list[float | None]] = {}
    for cell in MEANS["cells"]:
        noise = cell["perturb"].split(",")[0].removeprefix("pose_noise_xy=")
        scores.setdefault(noise, []).append(cell["score"])
    found: list[dict[str, object]] = []
    for noise, values in scores.items():
        stats = cast(Any, sweep)._stats(values)
        found.append({"pose_noise_xy": noise, "mean": stats.mean, "n": stats.n})
    assert found == MEANS["aggregates"]
