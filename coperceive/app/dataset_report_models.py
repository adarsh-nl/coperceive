# SPDX-License-Identifier: Apache-2.0
"""Request and response models of the dataset report routes (``/api/dataset-stats``).

The bodies are the answers of :mod:`coperceive.dataset_stats.app`, which
``coperceive dataset app`` prints too; a test holds route and command equal, so a key
missing here fails there.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, Field


class DatasetStatsTotals(BaseModel):
    scenes: int
    samples: int
    agents: int
    boxes: int


class DatasetStatsEntry(BaseModel):
    """One statistics document. ``folder`` is ``.`` for the served folder itself. A document
    that cannot be used has ``problem`` (what is wrong and what to do) and no label."""

    folder: str
    label: str | None
    totals: DatasetStatsTotals | None
    unreadable: int | None
    problem: str | None


class DatasetStatsList(BaseModel):
    documents: list[DatasetStatsEntry]


class DatasetReportRequest(BaseModel):
    """The folders of the documents to compare, as the list names them; the first is the
    reference."""

    folders: Annotated[list[Annotated[str, Field(max_length=255)]], Field(max_length=64)]


class DatasetReport(BaseModel):
    """``html`` is the page ``coperceive dataset diff --html`` writes for these documents, or
    null with ``error``: why there is no report and what to do."""

    folders: list[str]
    labels: list[str]
    differing: list[str]
    html: str | None
    error: str | None
