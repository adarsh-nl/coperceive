# SPDX-License-Identifier: Apache-2.0
"""The compare warning's wording, shared with the viewer.

``tests/fixtures/preset_warning/vectors.json`` holds pairs of runs (the presets their scenes
record) and the warning ``coperceive eval compare`` prints for them.
``web/src/viewer/presetWarning.test.ts`` holds the viewer's compare menu to the same file, so
the two cannot drift apart.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import cast

from coperceive.evaluation.report import PRESET_WARNING, Row, preset_warning

VECTORS = Path(__file__).parent / "fixtures" / "preset_warning" / "vectors.json"


def _cases() -> list[dict[str, object]]:
    document = cast(dict[str, object], json.loads(VECTORS.read_text(encoding="utf-8")))
    return cast(list[dict[str, object]], document["cases"])


def _rows(run_id: str, presets: object) -> list[Row]:
    rows: list[Row] = []
    for index, item in enumerate(cast(list[dict[str, str] | None], presets)):
        preset = None if item is None else (item["id"], item["sha256"])
        rows.append(Row(f"scene-{index}", "ego", "fused", {}, run_id=run_id, preset=preset))
    return rows


def test_every_vector_is_the_warning_eval_compare_prints() -> None:
    cases = _cases()
    assert len(cases) >= 15
    kinds = {case["difference"] for case in cases}
    assert kinds == {None, "id", "sha256", "missing", "mixed"}, kinds
    for case in cases:
        a, b = str(case["a"]), str(case["b"])
        warning = preset_warning(a, _rows(a, case["a_presets"]), b, _rows(b, case["b_presets"]))
        if case["message"] is None:
            assert warning is None, case["name"]
            continue
        assert warning is not None, case["name"]
        assert warning == {
            "kind": PRESET_WARNING,
            "runs": [a, b],
            "difference": case["difference"],
            "message": case["message"],
        }, case["name"]
