# SPDX-License-Identifier: Apache-2.0
"""Response model of ``GET /api/predictions/{run_id}/capsule``.

Declared so the OpenAPI document and the generated TypeScript types cover the body, which
:func:`coperceive.repro.run_capsule.read_run_capsule` builds; a test holds the two equal.
``capsule`` is the document as the file holds it: its own schema is the repro card's.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel


class RunCapsule(BaseModel):
    run_id: str
    # present: the file was read and checked; missing: the run has none (command writes one);
    # refused: problem says why nothing is shown (the file, or the run's run.json).
    state: Literal["present", "missing", "refused"]
    # run: <predictions>/<run_id>/capsule.json; bundle: the opened bundle's repro/card.json.
    source: Literal["run", "bundle"]
    schema_version: int | None
    sha256: str | None
    size_bytes: int | None
    capsule: dict[str, Any] | None
    problem: str | None
    command: str | None
    # Set when state is missing, and says which command `command` is: job_spec (a model run
    # with its job spec), no_job_spec (a model run without one: --allow-no-job-spec),
    # no_provenance (a run not made by coperceive model run: a version 1 card, no
    # --capsule), bundle (the run of an opened bundle: the sender's bundle export).
    missing_reason: Literal["job_spec", "no_job_spec", "no_provenance", "bundle"] | None
