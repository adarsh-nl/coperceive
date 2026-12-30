# SPDX-License-Identifier: Apache-2.0
"""FastAPI app: health, allow-listed jobs, SSE, and a path-confined file read."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import dataclasses
import functools
import hmac
import io
import json
import os
import re
import sqlite3
import threading
import time
from collections.abc import AsyncIterator, Callable, Sequence
from pathlib import Path
from typing import Annotated, Literal, TypeVar, cast

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image
from pydantic import BaseModel, ConfigDict, Field
from starlette.datastructures import Headers

from coperceive.adapters.scene_paths import ScenePathError, scene_path
from coperceive.app import bundle_jobs
from coperceive.app.box_comparison_models import BoxComparison
from coperceive.app.budget_routes import add_budget_routes
from coperceive.app.capsule_models import RunCapsule
from coperceive.app.contribution_models import ContributionFrame, ContributionView
from coperceive.app.dataset_report_models import (
    DatasetReport,
    DatasetReportRequest,
    DatasetStatsList,
)
from coperceive.app.failure_models import FailureMinerView
from coperceive.app.fault_preview_models import FaultModels, FaultPreview, FaultPreviewRequest
from coperceive.app.feature_view import FeatureIndexView, frame_planes, scene_features
from coperceive.app.jobs import (
    CSRF_HEADER,
    JobsDatabaseError,
    confine,
    confine_media,
    list_jobs,
    open_db,
    run_job,
)
from coperceive.app.label_export import add_label_export_routes
from coperceive.app.lease import ViewerLease
from coperceive.app.lease import renews as lease_renews
from coperceive.app.live_routes import add_live_routes
from coperceive.app.patch_views import (
    Kind,
    LibraryBasis,
    LibraryScene,
    PatchAcceptRequest,
    PatchCopyRequest,
    PatchedFrames,
    PatchEditRequest,
    PatchFillRequest,
    PatchHistory,
    PatchList,
    PatchPlan,
    PatchQueueKey,
    PatchQueueProgress,
    PatchReviewRequest,
    PatchStartRequest,
    PatchStepRequest,
    PatchSuggestions,
    QueueFilter,
    ReviewQueues,
    history_view,
    patch_list,
    plan_view,
    suggestions_view,
)
from coperceive.app.payload_models import PayloadSizes
from coperceive.camera_images import served_candidates
from coperceive.contributionview import frame_view as contribution_frame
from coperceive.contributionview import scene_view as contribution_scene
from coperceive.contributionview import table_csv as contribution_csv
from coperceive.dataset_stats.app import answer as dataset_report_answer
from coperceive.dataset_stats.spec import DatasetStatsError
from coperceive.disagreement import DisagreementError, DisagreementThresholds, SceneView
from coperceive.errors import CoperceiveError
from coperceive.evaluation.commands import FailuresRequest, failure_weights
from coperceive.evaluation.failures import FailureWeights
from coperceive.evaluation.predictions import predictions_root
from coperceive.evalview import (
    EvalViewError,
    box_comparison,
    frame_rows,
    run_failures,
    runs_for_scene,
    series,
)
from coperceive.hdmap.store import HdMap, find_map, load_map, scene_map_name
from coperceive.images import open_image
from coperceive.model import PointCloud, Scene
from coperceive.models.faults import fault_models, installed_manifest
from coperceive.models.registry import RegistryError
from coperceive.models.spec import ModelSpecError
from coperceive.paper_export import (
    PaperAddressError,
    PaperExportError,
    PaperFrame,
    PaperInputs,
    PaperOptions,
    discover_sidecars,
    export_paper,
    repro_card_directory,
    resolve_dataset_id,
)
from coperceive.patches.apply import PatchedScene
from coperceive.patches.files import (
    PatchConflict,
    PatchMissing,
    append_entry,
    append_step,
    check_unchanged,
    create_patch,
    read_patch_file,
)
from coperceive.patches.format import BoxKey, Patch, PatchError, box_key, patch_id_problem
from coperceive.patches.library import library_basis, library_scene
from coperceive.patches.plan import Plan, copy_plan, fill_plan, plan_edits
from coperceive.patches.queue import ReviewQueue, queue_document, review_entry, review_queue
from coperceive.patches.suggest import Ask, Suggestions, suggest, suggestion_edits
from coperceive.payload_sizes import PayloadError, check_ids, measure_payloads
from coperceive.plot import (
    PlotError,
    PlotNotFound,
    PlotResult,
    prediction_draws,
    render_bev,
    render_overlay,
)
from coperceive.remote_view.client import StreamRefused, StreamUnavailable
from coperceive.remote_view.scenes import RemoteScenes
from coperceive.remote_view.stats import DEFAULT_CAPACITY, SampleStats
from coperceive.repro.run_capsule import CapsuleRouteError, bundle_card, read_run_capsule
from coperceive.rerun_export import RerunUnavailable, export_rerun
from coperceive.robustness.preview import PreviewError, Sweeps, choose_ego, fault_preview
from coperceive.robustness.spec import PerturbationError, load_perturbation
from coperceive.ros2.live import LiveSession
from coperceive.search.service import answer as scene_search_answer
from coperceive.seen_by import adapter_name, dataset_of, seen_by_for_scene
from coperceive.sequence_export import (
    FORMATS,
    SequenceExport,
    SequenceExportError,
    SequenceNotFound,
    export_camera_sequence,
    export_rendered_frames,
    samples_in_range,
)
from coperceive.store import read_scene
from coperceive.viewdata import (
    frame_document,
    frame_points,
    image_path,
    pose_times,
    scene_directories,
    summarize,
    world_points,
)

_IMAGE_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}

_STATIC = Path(__file__).resolve().parent / "static"
_THUMBNAIL_WIDTH_MAX = 1280

# The viewer's stream timing: bounded samples (a ring per statistic) and exact
# counters, so a long session does not grow memory. The schema string versions
# the additive JSON of GET /api/stream-stats.
_STREAM_STATS_SCHEMA = "coperceive-stream-stats-1"
_STREAM_STATS_CAPACITY = DEFAULT_CAPACITY
_STREAM_ENDPOINTS = ("frame", "points", "image")
# How often the async points endpoint checks whether the browser went away; a
# disconnected viewer cancels the remote read it no longer needs. The read is
# then given a moment to finish so no worker is left behind a closed request.
_DISCONNECT_POLL_S = 0.05
_DISCONNECT_CANCEL_WAIT_S = 1.0
_EMPTY_TIMING: dict[str, float | int] = {"count": 0, "p50": 0.0, "p95": 0.0, "max": 0.0}


_CSRF_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

# The names a browser on this machine uses for a loopback server. A page served
# from any other name (a DNS-rebinding domain, a LAN name) keeps that name in
# its Host header even when it resolves to 127.0.0.1.
_LOOPBACK_HOSTNAMES = ("127.0.0.1", "localhost", "[::1]")


def _route_path(scope: dict[str, object]) -> str:
    """The path Starlette's router matches: ``scope["path"]`` without ``root_path``.

    Uvicorn puts ``--root-path`` in front of the request path and the router
    strips it again (``starlette._utils.get_route_path``, mirrored here), so the
    guard has to decide on the same path or a prefixed request skips it.
    """
    path = str(scope.get("path", ""))
    root_path = str(scope.get("root_path", "") or "")
    if not root_path or not path.startswith(root_path):
        return path
    if path == root_path:
        return ""
    if path[len(root_path)] == "/":
        return path[len(root_path) :]
    return path


def _is_api(path: str) -> bool:
    return path == "/api" or path.startswith("/api/")


def _loopback_host(scope: dict[str, object], headers: Headers, port: int) -> bool:
    """True when the one Host header names a loopback address on ``port``.

    ``port`` 0 means the port the server listens on (``scope["server"]``), for a
    server started on an ephemeral port.
    """
    values = headers.getlist("host")
    if len(values) != 1:
        return False
    expected = port
    if expected == 0:
        server = scope.get("server")
        listening = list(cast(Sequence[object], server)) if isinstance(server, tuple | list) else []
        if len(listening) != 2 or not isinstance(listening[1], int):
            return False
        expected = listening[1]
    host = values[0].strip().lower()
    default_port = 443 if scope.get("scheme") == "https" else 80
    for name in _LOOPBACK_HOSTNAMES:
        if host == f"{name}:{expected}" or (expected == default_port and host == name):
            return True
    return False


class _CsvResponse(Response):
    """A CSV body; the API description then names ``text/csv`` for the route that sends it."""

    media_type = "text/csv"


class _AuthAndCsrfMiddleware:
    """Bearer-token and CSRF checks for ``/api`` as plain ASGI middleware.

    The token is fixed when the middleware is constructed, not read back from
    ``scope["app"]``: a request must never be able to make the guard skip
    authentication by presenting a scope without that state. Constructing the
    middleware without a token and without ``allow_anonymous`` fails closed with
    a 500 for every ``/api`` request. ``allow_anonymous`` is the explicit
    loopback-only mode ``create_app`` opts into when it has no token; the CSRF
    check still runs in both modes. Whether a request is ``/api`` is decided on
    the route path (``root_path`` removed), the path the router serves.

    ``loopback_port`` (``coperceive serve`` without a token) also refuses, with
    a 400, every HTTP request whose Host is not 127.0.0.1, localhost or [::1] on
    that port, so a DNS-rebinding page cannot use the token-less API.
    """

    def __init__(
        self,
        app: object,
        token: str | None = None,
        *,
        allow_anonymous: bool = False,
        loopback_port: int | None = None,
    ) -> None:
        self.app = app
        self.token = token
        self.allow_anonymous = allow_anonymous
        self.loopback_port = loopback_port

    async def __call__(self, scope: dict[str, object], receive: object, send: object) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)  # type: ignore[operator]
            return
        headers = Headers(scope=scope)  # type: ignore[arg-type]
        if self.loopback_port is not None and not _loopback_host(
            scope, headers, self.loopback_port
        ):
            await _json_error(
                400,
                "host not allowed: without a token this server answers only "
                "127.0.0.1, localhost or [::1] on its own port",
            )(scope, receive, send)  # type: ignore[arg-type]
            return
        if scope.get("method") == "OPTIONS" or not _is_api(_route_path(scope)):
            await self.app(scope, receive, send)  # type: ignore[operator]
            return
        if not self.token:
            if not self.allow_anonymous:
                await _json_error(500, "server authentication is not configured")(
                    scope, receive, send
                )
                return
        else:
            header = headers.get("authorization", "")
            prefix = "Bearer "
            if not (
                header.startswith(prefix) and hmac.compare_digest(header[len(prefix) :], self.token)
            ):
                await _json_error(401, "bearer token required")(scope, receive, send)
                return
        if scope.get("method") in _CSRF_METHODS and headers.get(CSRF_HEADER) != "1":
            await _json_error(403, f"missing {CSRF_HEADER}: 1")(scope, receive, send)
            return
        await self.app(scope, receive, send)  # type: ignore[operator]


class _LeaseMiddleware:
    """Renews the viewer job's lease (:mod:`coperceive.app.lease`) on each ``/api``
    request that counts as use, when it arrives and when it has been answered (a long
    read still renews at its end).

    ``create_app`` adds it before the auth guard. Starlette makes the last-added
    middleware the outermost, so this one runs inside the guard and sees only
    requests that passed authentication: a stranger's 401 never renews the lease.
    """

    def __init__(self, app: object, lease: ViewerLease) -> None:
        self.app = app
        self.lease = lease

    async def __call__(self, scope: dict[str, object], receive: object, send: object) -> None:
        if (
            scope.get("type") != "http"
            or scope.get("method") == "OPTIONS"
            or not lease_renews(_route_path(scope))
        ):
            await self.app(scope, receive, send)  # type: ignore[operator]
            return
        self.lease.renew()
        try:
            await self.app(scope, receive, send)  # type: ignore[operator]
        finally:
            self.lease.renew()


class _StreamHttpStats:
    """Bounded, thread-safe timings for the viewer's stream-backed HTTP requests.

    ``http_ms`` is the viewer-side start→done time of ``/frame``, ``/points``
    and ``/image`` (with the bytes each served); ``queue_ms``/``read_ms``/
    ``transfer_ms`` come from the StreamClient, one sample per stream request it
    answered. Counters are exact; the sample rings hold the last
    ``_STREAM_STATS_CAPACITY`` values.
    """

    def __init__(self, capacity: int = _STREAM_STATS_CAPACITY) -> None:
        self._lock = threading.Lock()
        self._http_ms = SampleStats(capacity)
        self._requests = 0
        self._bytes = 0
        self._active = 0
        self._cancelled = 0
        self._endpoint_http = {name: SampleStats(capacity) for name in _STREAM_ENDPOINTS}
        self._endpoint_requests = dict.fromkeys(_STREAM_ENDPOINTS, 0)
        self._endpoint_bytes = dict.fromkeys(_STREAM_ENDPOINTS, 0)

    def begin(self) -> None:
        with self._lock:
            self._active += 1

    def finish(
        self, endpoint: str, started: float, nbytes: int = 0, *, cancelled: bool = False
    ) -> None:
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        with self._lock:
            self._active = max(0, self._active - 1)
            self._requests += 1
            self._bytes += max(0, nbytes)
            if cancelled:
                self._cancelled += 1
            if endpoint in self._endpoint_http:
                self._endpoint_requests[endpoint] += 1
                self._endpoint_bytes[endpoint] += max(0, nbytes)
                self._endpoint_http[endpoint].add(elapsed_ms)
        self._http_ms.add(elapsed_ms)

    def snapshot(self, client: object | None) -> dict[str, object]:
        client_stats: dict[str, object] = {}
        if client is not None:
            stats_reader = getattr(client, "stats", None)
            if callable(stats_reader):
                try:
                    loaded = stats_reader()
                except Exception:  # stats must never break the endpoint
                    loaded = None
                if isinstance(loaded, dict):
                    client_stats = loaded
        with self._lock:
            by_endpoint = {
                name: {
                    "requests": self._endpoint_requests[name],
                    "bytes": self._endpoint_bytes[name],
                    "http_ms": (
                        self._endpoint_http[name].snapshot()
                        if len(self._endpoint_http[name])
                        else dict(_EMPTY_TIMING)
                    ),
                }
                for name in _STREAM_ENDPOINTS
            }
            active = self._active
            cancelled = self._cancelled
            requests = self._requests
            bytes_served = self._bytes
            http_ms = self._http_ms.snapshot() if len(self._http_ms) else dict(_EMPTY_TIMING)

        def timing(key: str) -> object:
            return client_stats.get(key) or dict(_EMPTY_TIMING)

        return {
            "schema": _STREAM_STATS_SCHEMA,
            "requests": requests,
            "bytes": bytes_served,
            "queue_ms": timing("queue_ms"),
            "read_ms": timing("read_ms"),
            "transfer_ms": timing("transfer_ms"),
            "active": active,
            "queued": int(client_stats.get("outstanding") or 0),
            "samples": len(self._http_ms),
            "cancelled": cancelled,
            "http_ms": http_ms,
            "by_endpoint": by_endpoint,
            "remote": client_stats,
        }


@functools.lru_cache(maxsize=256)
def _thumbnail_bytes(path: str, mtime_ns: int, width: int) -> bytes:
    """A small JPEG for the camera strip/split pane; full resolution stays on disk."""
    with open_image(path) as opened:
        image = opened.convert("RGB")
        image.thumbnail((width, width), Image.Resampling.LANCZOS)
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=80)
        return buffer.getvalue()


_MISSING_VIEWER_PAGE = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>coperceive — viewer not built</title></head>
<body style="font-family: system-ui, sans-serif; max-width: 40rem;
             margin: 4rem auto; padding: 0 1rem;">
<h1>The viewer isn’t built in this checkout</h1>
<p>This is a source checkout, so the web page was not built. The HTTP API keeps working.</p>
<p>Build it once:</p>
<pre><code>bash scripts/build_web_static.sh</code></pre>
<p>or install a release wheel, which already contains the built viewer.</p>
</body>
</html>
"""


class JobRequest(BaseModel):
    name: str = Field(examples=["echo"])
    args: list[str] = Field(default_factory=list)


class SequenceRequest(BaseModel):
    agent_id: str
    sensor_id: str
    start_us: int | None = None
    end_us: int | None = None
    fps: int = 10
    width: int = 0
    height: int = 0
    format: str


class PlotRequest(BaseModel):
    time_us: int | None = None
    format: str = "png"
    theme: str = "dark"
    color_by: str = "agent"
    # "type" (one colour per agent type) or "agent" (one colour per agent, as in the viewer).
    agent_colors: str = "type"
    points: bool = True
    boxes: bool = True
    map: bool = True
    box_style: str = "wire"
    hidden_classes: list[str] = Field(default_factory=list)
    agents: list[str] | None = None
    run_id: str | None = None


class OverlayRequest(BaseModel):
    agent_id: str
    sensor_id: str
    time_us: int | None = None
    format: str = "png"
    theme: str = "dark"
    color_by: str = "agent"
    agent_colors: str = "type"
    points: bool = True
    boxes: bool = True
    box_style: str = "wire"
    hidden_classes: list[str] = Field(default_factory=list)
    agents: list[str] | None = None


class PaperFrameIn(BaseModel):
    scene_id: str
    time_us: int
    agent_id: str | None = None
    sensor_id: str | None = None


class PaperExportRequest(BaseModel):
    run_id: str | None = None
    decimals: int = 3
    bold_best: bool = True
    include_counts: bool = True
    metrics: list[str] = Field(default_factory=lambda: ["precision", "recall", "ap"])
    qualitative: bool = False
    allow_datasets: list[str] = Field(default_factory=list)
    capsules: bool = False
    capsule_base_url: str | None = None
    frames: list[PaperFrameIn] = Field(default_factory=list)
    agent_colors: str = "type"
    # A second run to draw beside ``run_id`` in the qualitative frames, and the output
    # (agent and source) of those figures; without one, the output the viewer opens on.
    # ``radius_m`` keeps their panels to that many metres around the output's agent.
    against: str | None = None
    agent_id: str | None = None
    source: str | None = None
    radius_m: float | None = None


class ViewSequenceRequest(BaseModel):
    format: str
    fps: int
    start_us: int
    end_us: int
    frames_b64: list[str] = Field(default_factory=list)


class SceneSearchRequest(BaseModel):
    """A query in the scene query language (docs/guides/search-scenes.md). The parser
    enforces its limits: 2,000 characters and 24 nested levels."""

    query: str


class SceneIndexState(BaseModel):
    """The scene index of the served folder. ``new`` counts the scenes that are not in the
    index (new, or not readable); ``detail`` says why an ``unavailable`` index cannot be
    used and what to do."""

    state: Literal["missing", "current", "out_of_date", "unreadable", "unavailable", "building"]
    scenes_found: int
    scenes_indexed: int
    changed: int
    new: int
    removed: int
    detail: str | None


class SceneIndexFailure(BaseModel):
    path: str
    reason: str


class SceneIndexBuild(BaseModel):
    """One step of a build. ``more`` is true while scenes are still to be read: ask again."""

    indexed: int
    reused: int
    removed: int
    failed: list[SceneIndexFailure]
    more: bool


class SceneSearchHit(BaseModel):
    scene_id: str
    path: str
    time_us: int | None
    sample_index: int | None
    samples_matched: int | None
    times_us: list[int] | None


class SceneIndexCheck(BaseModel):
    changed: list[str]
    new: list[str]
    removed: list[str]


class SceneSearchResult(BaseModel):
    """The document that ``coperceive scenes search --json`` prints."""

    format: str
    format_version: int
    query: str
    scenes_searched: int
    hits: list[SceneSearchHit]
    no_value: dict[str, int]
    unknown_classes: list[str]
    index_check: SceneIndexCheck | None


class SceneQueryError(BaseModel):
    """A mistake in the query. ``position`` is the 0-based offset of the problem and
    ``pointer`` the query with a caret under it, as the command prints it."""

    code: str
    message: str
    position: int
    pointer: str


class SceneSearchAnswer(BaseModel):
    """``index`` always; ``build`` after a build step; ``result`` and ``notes`` after a
    search, or ``error`` when the query is wrong."""

    index: SceneIndexState
    build: SceneIndexBuild | None
    result: SceneSearchResult | None
    notes: list[str]
    error: SceneQueryError | None


class SceneQueryTranslateRequest(BaseModel):
    """A sentence in plain English for the language model server at ``endpoint``, which
    must be exactly ``http://127.0.0.1:PORT``; ``model`` is its model name, when it needs
    one. Only the sentence and the description of the query language are sent."""

    sentence: str
    endpoint: str
    model: str = ""


class SceneQueryTranslation(BaseModel):
    """What ``coperceive scenes translate --json`` prints: ``query`` the model's query,
    which is never run; ``error`` the mistake the parser finds in it; ``problem`` why there
    is no query."""

    query: str | None
    error: SceneQueryError | None
    problem: str | None


_LIMITS = DisagreementThresholds()


class DisagreementLimits(BaseModel):
    """The thresholds of ``coperceive disagreement``, with the same defaults."""

    center_m: float = _LIMITS.center_m
    yaw_deg: float = _LIMITS.yaw_deg
    size_m: float = _LIMITS.size_m
    timing_ms: float = _LIMITS.timing_ms
    match_center_m: float = _LIMITS.match_center_m
    match_size_fraction: float = _LIMITS.match_size_fraction


class DisagreementQuery(DisagreementLimits):
    """The route's query: a misspelt threshold is refused (422), as the command refuses an
    unknown option, instead of being left out and answered with the default."""

    model_config = ConfigDict(extra="forbid")

    time_us: int


class _RecordHead(BaseModel):
    time_us: int
    agent_a: str
    agent_b: str
    score: float


class _RecordBoxA(_RecordHead):
    row_a: int
    track_id_a: str | None
    category_a: str
    center_a: tuple[float, float, float]


class PresenceRecord(_RecordBoxA):
    kind: Literal["presence"]
    listed_adjacent: Literal["both", "before", "after", "neither", "unknown"]
    adjacent_time_us: tuple[int | None, int | None]
    visibility_a: float | None


class _RecordPair(_RecordBoxA):
    match: Literal["shared_track", "same_id", "computed"]
    row_b: int
    track_id_b: str | None
    category_b: str


class GeometryRecord(_RecordPair):
    kind: Literal["geometry"]
    center_m: float
    yaw_deg: float
    size_m: tuple[float, float, float]
    exceeded: list[Literal["center", "yaw", "length", "width", "height"]]


class ClassRecord(_RecordPair):
    kind: Literal["class"]


class TimingRecord(_RecordHead):
    kind: Literal["timing"]
    other_time_us: int
    gap_ms: float
    agent_b_has_pose: bool


class DisagreementEntry(BaseModel):
    """One record as the report lists it, and where its boxes are in the frame document."""

    record: Annotated[
        PresenceRecord | GeometryRecord | ClassRecord | TimingRecord, Field(discriminator="kind")
    ]
    box_a: int | None
    box_b: int | None
    pair_gate_m: float | None


class PatchQueueEntry(BaseModel):
    """One entry of the review queue: the record (found ``count`` times where rows are
    identical), its boxes' keys (agent A's first), and its mark. ``stale_because`` says what
    changed since a mark that does not hold any more, ``replaced_by`` which entries the edits
    made out of a ``replaced`` one."""

    state: Literal["open", "reviewed", "stale", "resolved", "replaced"]
    stale_because: list[Literal["boxes", "thresholds", "record"]]
    replaced_by: list[PatchQueueKey]
    sample_score: float
    record: Annotated[
        PresenceRecord | GeometryRecord | ClassRecord | TimingRecord, Field(discriminator="kind")
    ]
    count: int
    pair_gate_m: float | None
    boxes: list[dict[str, str]]
    boxes_sha256: str
    record_sha256: str
    mark: str | None
    note: str | None


class DisagreementSeenBy(BaseModel):
    available: bool
    dataset: str
    field: str


class PatchQueue(BaseModel):
    """The review queue of one scene with a patch of ``log_entries`` log entries applied, as
    ``coperceive patches queue --json`` gives it. ``gone`` holds the entries of the stored
    scene that the edits resolved or replaced. ``entries_total`` and ``gone_total`` count what
    the filters leave; the lists hold at most ``max_entries`` of them."""

    scene_id: str
    patch_id: str | None
    log_entries: int
    thresholds: dict[str, float]
    seen_by: DisagreementSeenBy
    score: float
    stored_score: float
    progress: PatchQueueProgress
    kind: Kind | None
    unreviewed: bool
    entries: list[PatchQueueEntry]
    entries_total: int
    gone: list[PatchQueueEntry]
    gone_total: int


class DisagreementScoreRule(BaseModel):
    formula: str
    unit: str
    weights: dict[str, float]


class DisagreementSampleScore(BaseModel):
    time_us: int
    score: float


class DisagreementSample(DisagreementSampleScore):
    counts: dict[str, int]


class DisagreementView(BaseModel):
    scene_id: str
    thresholds: DisagreementLimits
    score_rule: DisagreementScoreRule
    seen_by: DisagreementSeenBy
    agents: list[str]
    unlabelled_agents: list[str]
    boxes_unplaced: int
    score: float
    counts: dict[str, int]
    id_pairs_beyond_gate: int
    samples: list[DisagreementSampleScore]
    time_us: int
    sample: DisagreementSample | None
    records: list[DisagreementEntry]
    records_total: int
    records_omitted: int
    max_records: int


class FailuresQuery(BaseModel):
    """The flags of ``coperceive eval failures``, by the same names (``named_list`` is
    ``--list``, ``weights`` the JSON text of a ``--weights`` file). A misspelt name is
    refused (422) instead of being left out and answered with the default."""

    model_config = ConfigDict(extra="forbid")

    group_by: str | None = None
    named_list: str | None = None
    against: str | None = None
    top: int = 50
    weights: str | None = None
    latency_run: str | None = None
    distance_bins: str | None = None
    visibility_bins: str | None = None
    pose_bins: str | None = None
    timing_bins: str | None = None


_EXPORT_NAME = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def create_app(
    *,
    root: str | Path,
    token: str | None,
    root_path: str = "",
    maps: str | Path | None = None,
    predictions: str | Path | None = None,
    static: str | Path | None = None,
    media_roots: Sequence[str | Path] = (),
    allow_origin: str | None = None,
    remote: RemoteScenes | None = None,
    loopback_port: int | None = None,
    bundle_info: str | Path | None = None,
    lease: ViewerLease | None = None,
    live: LiveSession | None = None,
    network: bool = False,
) -> FastAPI:
    """The app over ``root``.

    ``predictions`` is the predictions root (``docs/spec/predictions.md`` §Layout);
    without it, ``<root>/predictions`` is used when it holds a run, else the
    prediction routes answer 404 ``no predictions root``. ``static`` replaces the
    packaged page with another build directory. ``media_roots`` are directories a
    scene's image links may resolve into (a staged scene links ``<side>/camera``
    to the dataset copy); without them an image outside the scene is 400.
    ``loopback_port`` makes every request carry a loopback Host header on that
    port (0: the listening port); ``coperceive serve`` sets it when it has no
    token.
    ``bundle_info`` is an opened result bundle's ``open.json``: its per-scene
    sensor decision (included, from the recipient's local copy, or omitted with
    the dataset-licence note) is added to the scene summary, and the viewer says so.
    ``lease`` is the viewer job's lease (``coperceive serve --heartbeat-file``): renewed
    while authenticated ``/api`` requests arrive, so the job's watchdog ends it only
    once the viewer is idle.
    ``live`` is the session of ``coperceive ros2 live``, which the ``/api/live`` routes
    read; without it they answer 404.
    ``network`` says that the server listens on an address other computers can reach: it then
    takes no folder outside ``root`` from a page (``coperceive/app/label_export.py``).
    """
    root_path_obj = Path(root).resolve()
    root_path_obj.mkdir(parents=True, exist_ok=True)
    # A bundle is read-only: its viewer jobs database lives in a private temp
    # folder, never inside the extracted bundle or the library. The folder is
    # removed at shutdown; stale ones are swept when the next one is made.
    jobs_folder = bundle_jobs.create() if bundle_info is not None else None

    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            if jobs_folder is not None:
                jobs_folder.remove()

    app = FastAPI(
        title="coperceive",
        version="0.0.0",
        root_path=root_path,
        description="Local cooperative-perception data app.",
        lifespan=lifespan,
    )
    if allow_origin:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=[allow_origin],
            allow_credentials=False,
            allow_methods=["GET", "POST", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type", "X-Coperceive-Request"],
        )
    app.state.root = root_path_obj
    app.state.token = token
    app.state.db_path = (
        jobs_folder.database if jobs_folder is not None else root_path_obj / "jobs.sqlite"
    )
    app.state.scene_cache = _SceneCache()
    # The disagreement of the cached scene under one set of thresholds (see _disagreement_view),
    # and the lock that makes requests arriving during the first analysis wait for it.
    app.state.disagreement = None
    app.state.disagreement_lock = threading.Lock()
    # The recipient's own copy of a bundle's scene (sensor bytes only), read in place.
    app.state.bundle_local_cache = _SceneCache()
    app.state.maps = _maps_root(root_path_obj, maps)
    app.state.map_cache = {}
    app.state.predictions = predictions_root(
        root_path_obj, None if predictions is None else Path(predictions).resolve()
    )
    app.state.media_roots = tuple(Path(item).resolve() for item in media_roots)
    # A cluster dataset viewed over SSH: `root` is the local mirror, the scenes
    # and their point sweeps and images come from `remote` (docs/datasets/cluster-datasets.md).
    app.state.remote = remote
    app.state.bundle_info = _load_bundle_info(bundle_info)
    # The opened bundle's folder and run: its repro/card.json is that run's capsule.
    app.state.bundle_card = bundle_card(bundle_info, app.state.bundle_info)
    # Bounded per-request timings for the viewer (GET /api/stream-stats); the
    # data plane is the sidecar -> StreamClient -> streamer, not Rust.
    app.state.stream_stats = _StreamHttpStats()
    # Held while a build step of the scene index runs: one step at a time.
    app.state.scene_index_lock = threading.Lock()
    # The cached scene with one annotation patch applied, for the patched frame route.
    app.state.patched_frames = PatchedFrames()
    # The agents' disagreement in that scene with and without the patch, for the review queue.
    app.state.review_queues = ReviewQueues()
    # Held while one scene of the list of scenes to review is analysed: one at a time.
    app.state.library_lock = threading.Lock()
    # The converted messages of a `coperceive ros2 live` session (coperceive/app/live_routes.py).
    app.state.live = live
    static_dir = _STATIC if static is None else Path(static).resolve()

    # A pure ASGI guard, not BaseHTTPMiddleware: that wrapper hides the receive
    # channel, so downstream request.is_disconnected() never sees a browser
    # that went away (the points endpoint relies on it to cancel a remote read).
    # The token is passed in at construction so the guard cannot fail open; with
    # no token this app is the loopback-only mode (`coperceive serve` refuses a
    # non-loopback host without a token, and passes loopback_port so a foreign
    # Host is refused too), and the guard still enforces CSRF.
    if lease is not None:
        # Added before the guard, so it runs inside it (see _LeaseMiddleware).
        app.add_middleware(_LeaseMiddleware, lease=lease)
    app.add_middleware(
        _AuthAndCsrfMiddleware,
        token=token,
        allow_anonymous=token is None,
        loopback_port=loopback_port,
    )

    add_live_routes(app)
    add_budget_routes(app, _predictions_root, _remote_call)

    @app.get("/api/health")
    def health() -> dict[str, str]:
        # The page opens the live session of `coperceive ros2 live` when this names one.
        session = {} if live is None else {"live": "ros2"}
        return {"status": "ok", "root_path": root_path, **session}

    @app.get("/api/stream-stats")
    def stream_stats() -> dict[str, object]:
        """Versioned, bounded timings for streamed viewing (frame/points/image).

        The data plane is webview -> this Python sidecar -> StreamClient -> one
        SSH pipe -> the Python streamer; Rust only spawns the sidecar. The
        queue/read/transfer percentiles are the streamer's and client's own
        timings, so the viewer can show where a frame's time went.
        """
        remote = app.state.remote
        client = None if remote is None else remote.client
        return app.state.stream_stats.snapshot(client)

    @app.get("/api/jobs")
    def jobs() -> list[dict[str, object]]:
        conn = _open_jobs_db(app.state.db_path)
        try:
            return list_jobs(conn)
        finally:
            conn.close()

    @app.post("/api/jobs")
    def create_job(body: JobRequest) -> dict[str, int]:
        conn = _open_jobs_db(app.state.db_path)
        try:
            try:
                job_id = run_job(conn, app.state.root, body.name, body.args)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            conn.close()
        return {"id": job_id}

    @app.get("/api/events")
    async def events() -> StreamingResponse:
        # Refuse an unusable database before the stream starts, as a 400.
        _open_jobs_db(app.state.db_path).close()
        return StreamingResponse(_event_stream(app.state.db_path), media_type="text/event-stream")

    @app.get("/api/scenes")
    def scenes() -> list[dict[str, str]]:
        if app.state.remote is not None:
            return [
                {"scene_id": scene_id} for scene_id in sorted(_remote_call(app.state.remote.ready))
            ]
        return [
            {"scene_id": path.name}
            for path in scene_directories(app.state.root, require_complete=True)
        ]

    @app.get("/api/scenes/{scene_id}")
    def scene_summary(scene_id: str) -> dict[str, object]:
        scene, local_sensor = _view_scene(app, scene_id)
        body = summarize(scene)
        if app.state.remote is not None:
            body["point_sweeps"] = len(_remote_call(lambda: app.state.remote.sweeps(scene_id)))
            body["images_staged"] = _remote_images_staged(app, scene, scene_id)
            mirrored = _remote_call(lambda: app.state.remote.ensure(scene_id))
            body["seen_by"] = seen_by_for_scene(scene, adapter_name(mirrored))
            return body
        directory = local_sensor or _scene_dir(app.state.root, scene_id)
        body["images_staged"] = _images_staged(app, scene, directory)
        body["seen_by"] = seen_by_for_scene(scene, adapter_name(directory))
        bundle = _bundle_scene_view(app, scene_id)
        if bundle is not None:
            body["bundle"] = bundle
        return body

    @app.get("/api/scenes/{scene_id}/frame")
    def scene_frame(scene_id: str, time_us: int) -> dict[str, object]:
        stats = app.state.stream_stats
        stats.begin()
        started = time.perf_counter()
        try:
            scene, _local = _view_scene(app, scene_id)
            document = frame_document(scene, time_us)
            if app.state.remote is not None:
                document["point_sensors"] = [
                    {"agent_id": sweep.agent_id, "sensor_id": sweep.sensor_id, "count": sweep.count}
                    for sweep in _remote_call(lambda: app.state.remote.sweeps(scene_id)).values()
                    if sweep.time_us == time_us
                ]
            return document
        finally:
            stats.finish("frame", started)

    @app.get("/api/scenes/{scene_id}/map")
    def scene_map(scene_id: str, refresh: bool = False) -> dict[str, object]:
        scene = _cached_scene(app, scene_id)
        if refresh:
            # A map can be installed while the app runs; drop the cached "missing"
            # answer so the next request sees the new maps root.
            name = scene_map_name(scene)
            if name is not None and isinstance(app.state.map_cache, dict):
                app.state.map_cache.pop(name, None)
        return _map_summary(app, scene)

    @app.get("/api/scenes/{scene_id}/map/lines")
    def scene_map_lines(scene_id: str) -> Response:
        scene = _cached_scene(app, scene_id)
        hdmap = _scene_hdmap(app, scene)
        if hdmap is None:
            raise HTTPException(status_code=404, detail="map not found")
        return Response(content=hdmap.lines_blob(), media_type="application/octet-stream")

    @app.get("/api/scenes/{scene_id}/predictions")
    def scene_predictions(scene_id: str) -> dict[str, object]:
        _scene_dir(app.state.root, scene_id)
        root = _predictions_root(app)
        return _eval_view(lambda: runs_for_scene(root, scene_id))

    @app.get("/api/scenes/{scene_id}/predictions/{run_id}/frame")
    def scene_prediction_frame(
        scene_id: str, run_id: str, time_us: int, compare: str | None = None
    ) -> dict[str, object]:
        _scene_dir(app.state.root, scene_id)
        root = _predictions_root(app)
        return _eval_view(
            lambda: frame_rows(
                root,
                run_id,
                scene_id,
                time_us,
                compare=compare,
                scene=lambda: _cached_scene(app, scene_id),
            )
        )

    @app.get("/api/scenes/{scene_id}/predictions/{run_id}/series")
    def scene_prediction_series(
        scene_id: str, run_id: str, compare: str | None = None
    ) -> dict[str, object]:
        _scene_dir(app.state.root, scene_id)
        root = _predictions_root(app)
        return _eval_view(lambda: series(root, run_id, scene_id, compare=compare))

    @app.get("/api/scenes/{scene_id}/disagreement", response_model=DisagreementView)
    def scene_disagreement_view(
        scene_id: str, query: Annotated[DisagreementQuery, Query()]
    ) -> dict[str, object]:
        """Where the agents' ground truth disagrees (``coperceive disagreement`` on this one
        scene): the summary, every sample's score and the records at ``time_us``, at most
        1000 of them with the scored ones first."""
        try:
            limits = DisagreementThresholds(**query.model_dump(exclude={"time_us"}))
        except DisagreementError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        scene = _cached_scene(app, scene_id)
        if app.state.remote is not None:
            directory = _remote_call(lambda: app.state.remote.ensure(scene_id))
        else:
            directory = _bundle_local_scene(app, scene_id) or _scene_dir(app.state.root, scene_id)
        return _disagreement_view(app, scene, adapter_name(directory), limits).at(query.time_us)

    @app.get("/api/scenes/{scene_id}/patches", response_model=PatchList)
    def scene_patches(scene_id: str) -> dict[str, object]:
        """The scene's annotation patches, each with its number of log entries and whether it
        still matches the scene's boxes; ``available`` false, with the reason, where this app
        keeps no patches."""
        reason = _patches_unavailable(app)
        if reason is not None:
            if _scene_id_refused(scene_id):
                raise HTTPException(status_code=400, detail="bad scene id")
            return {"scene_id": scene_id, "available": False, "reason": reason, "patches": []}
        scene = _patch_scene(app, scene_id)
        return _patch_call(lambda: patch_list(app.state.root, scene))

    @app.post("/api/scenes/{scene_id}/patches", response_model=PatchHistory)
    def start_scene_patch(scene_id: str, body: PatchStartRequest) -> dict[str, object]:
        """``coperceive patches new``: an empty patch of the scene as it is now, created only
        where no file of that name exists (409 otherwise)."""
        scene = _patch_scene(app, scene_id)

        def start() -> dict[str, object]:
            create_patch(app.state.root, scene, body.patch_id)
            _path, document, patch = read_patch_file(app.state.root, scene_id, body.patch_id)
            return history_view(scene_id, document, patch)

        return _patch_call(start)

    @app.get("/api/scenes/{scene_id}/patches/{patch_id}/history", response_model=PatchHistory)
    def scene_patch_history(scene_id: str, patch_id: str) -> dict[str, object]:
        """Every log entry of the patch as the file holds it, each edit applied or undone."""
        _patch_scene(app, scene_id)

        def read() -> dict[str, object]:
            _path, document, patch = read_patch_file(app.state.root, scene_id, patch_id)
            return history_view(scene_id, document, patch)

        return _patch_call(read)

    @app.post("/api/scenes/{scene_id}/patches/{patch_id}/entries", response_model=PatchHistory)
    def append_scene_patch_edit(
        scene_id: str, patch_id: str, body: PatchEditRequest
    ) -> dict[str, object]:
        """Append one edit; it is written only when the patch with it passes the checker
        and applies to the scene."""
        return _append(app, scene_id, patch_id, body.entry(), body.expected_entries)

    @app.post("/api/scenes/{scene_id}/patches/{patch_id}/undo", response_model=PatchHistory)
    def undo_scene_patch_edit(
        scene_id: str, patch_id: str, body: PatchStepRequest
    ) -> dict[str, object]:
        """Append an undo: the most recent edit in effect is taken out of effect."""
        return _append(app, scene_id, patch_id, body.entry("undo"), body.expected_entries)

    @app.post("/api/scenes/{scene_id}/patches/{patch_id}/redo", response_model=PatchHistory)
    def redo_scene_patch_edit(
        scene_id: str, patch_id: str, body: PatchStepRequest
    ) -> dict[str, object]:
        """Append a redo: the most recently undone edit is put back into effect."""
        return _append(app, scene_id, patch_id, body.entry("redo"), body.expected_entries)

    @app.get("/api/scenes/{scene_id}/patches/{patch_id}/queue", response_model=PatchQueue)
    def scene_review_queue(
        scene_id: str, patch_id: str, query: Annotated[QueueFilter, Query()]
    ) -> dict[str, object]:
        """The review queue (``coperceive patches queue``) of the scene with the patch applied:
        where the agents' boxes disagree under the default thresholds, highest sample score
        first, with the patch's marks and the entries its edits removed."""
        scene = _patch_scene(app, scene_id)
        chosen = query.model_dump()
        return _patch_call(lambda: queue_document(_queue(app, scene, patch_id), **chosen))

    @app.post("/api/scenes/{scene_id}/patches/{patch_id}/reviews", response_model=PatchHistory)
    def mark_reviewed(scene_id: str, patch_id: str, body: PatchReviewRequest) -> dict[str, object]:
        """Mark an entry of the review queue as reviewed, or take its mark back: one step of
        undo, written only while the queue holds the entry as it was shown."""
        scene = _patch_scene(app, scene_id)

        def write() -> dict[str, object]:
            expected = body.expected_entries
            entry = review_entry(
                _queue(app, scene, patch_id, expected),
                body.key(),
                reviewed=body.reviewed,
                boxes_sha256=body.boxes_sha256,
                record_sha256=body.record_sha256,
                note=body.note,
            )
            document, patch = append_entry(
                app.state.root, scene, patch_id, entry, expected_entries=expected
            )
            return history_view(scene_id, document, patch)

        return _patch_call(write)

    @app.get("/api/scenes/{scene_id}/review-progress", response_model=LibraryScene)
    def scene_review_progress(scene_id: str, patch_id: str | None = None) -> dict[str, object]:
        """One scene of the list of scenes to review: the score and the counts that
        ``coperceive patches queue`` gives for it, with the patch ``patch_id`` applied where
        the scene has one. The scene is read from disk; the open scene stays as it is."""
        folder = _library_folder(app, scene_id, patch_id)
        with app.state.library_lock:
            return library_scene(app.state.root, folder, _LIMITS, patch_id)

    @app.get("/api/scenes/{scene_id}/review-basis", response_model=LibraryBasis)
    def scene_review_basis(scene_id: str, patch_id: str | None = None) -> dict[str, object]:
        """What the numbers of ``review-progress`` depend on now, without reading a table."""
        folder = _library_folder(app, scene_id, patch_id)
        return library_basis(app.state.root, folder, _LIMITS, patch_id)

    @app.get("/api/scenes/{scene_id}/patches/{patch_id}/copies", response_model=PatchPlan)
    def plan_box_copies(
        scene_id: str,
        patch_id: str,
        agent_id: str,
        time_us: int,
        track_id: str | None = None,
        row: str | None = None,
        added_by: str | None = None,
        keep_track_id: bool | None = None,
    ) -> dict[str, object]:
        """What copying one box to every other agent at its sample would add, and why an
        agent cannot get it. The box is named by exactly one of ``track_id``, ``row`` and
        ``added_by``. Without ``keep_track_id`` the copies keep the box's track id, except
        in a dataset whose ids are not shared between agents. Nothing is written."""
        given = {"track_id": track_id, "row": row, "added_by": added_by}
        key = {name: value for name, value in given.items() if value is not None}
        return _plan(app, scene_id, patch_id, _copy(agent_id, time_us, key, keep_track_id))

    @app.post("/api/scenes/{scene_id}/patches/{patch_id}/copies", response_model=PatchHistory)
    def append_box_copies(
        scene_id: str, patch_id: str, body: PatchCopyRequest
    ) -> dict[str, object]:
        """Add the copies to the agents named, as one undo step: all of them or none."""
        key = body.box.model_dump(exclude_none=True)
        make = _copy(body.agent_id, body.time_us, key, body.keep_track_id)
        return _append_plan(app, scene_id, patch_id, make, body, agents=body.agents)

    @app.get("/api/scenes/{scene_id}/patches/{patch_id}/fills", response_model=PatchPlan)
    def plan_track_fill(
        scene_id: str, patch_id: str, agent_id: str, track_id: str, start_us: int, end_us: int
    ) -> dict[str, object]:
        """What filling a track between two neighbouring keyframes would add, and why a
        sample between them cannot be filled. Nothing is written."""
        return _plan(app, scene_id, patch_id, _fill(agent_id, track_id, start_us, end_us))

    @app.post("/api/scenes/{scene_id}/patches/{patch_id}/fills", response_model=PatchHistory)
    def append_track_fill(
        scene_id: str, patch_id: str, body: PatchFillRequest
    ) -> dict[str, object]:
        """Add a box at every sample of the plan that can get one, as one undo step."""
        make = _fill(body.agent_id, body.track_id, body.start_us, body.end_us)
        return _append_plan(app, scene_id, patch_id, make, body)

    @app.get(
        "/api/scenes/{scene_id}/patches/{patch_id}/suggestions", response_model=PatchSuggestions
    )
    def plan_run_suggestions(
        scene_id: str,
        patch_id: str,
        run_id: str,
        agent_id: str,
        source: str,
        time_us: int,
        for_agent: str | None = None,
        min_score: float | None = None,
        category: str | None = None,
        overlap: float | None = None,
    ) -> dict[str, object]:
        """The boxes a run predicted for one output (``agent_id`` and ``source``) at a sample,
        as boxes that could be added for ``for_agent`` (the output's own agent when left out),
        each with the reason when it is not offered. Without ``min_score`` every score is
        kept; ``overlap`` is the BEV IoU from which an existing box counts as the same (the
        evaluation's display threshold when left out). Nothing is written."""
        ask = Ask(run_id, agent_id, source, time_us, for_agent, min_score, category, overlap)
        scene = _patch_scene(app, scene_id)
        return _patch_call(
            lambda: suggestions_view(scene_id, *_suggested(app, scene, patch_id, ask))
        )

    @app.post("/api/scenes/{scene_id}/patches/{patch_id}/suggestions", response_model=PatchHistory)
    def append_run_suggestions(
        scene_id: str, patch_id: str, body: PatchAcceptRequest
    ) -> dict[str, object]:
        """Add the accepted suggestions as ``add`` edits that name the run, as one undo step:
        all of them or none."""
        scene = _patch_scene(app, scene_id)

        def write() -> dict[str, object]:
            expected = body.expected_entries
            _patch, found = _suggested(app, scene, patch_id, body.ask(), expected)
            accept = [(item.row, item.track_id) for item in body.accept]
            edits = suggestion_edits(found, accept, boxes_sha256=body.boxes_sha256, note=body.note)
            document, patch = append_step(
                app.state.root, scene, patch_id, edits, expected_entries=expected
            )
            return history_view(scene_id, document, patch)

        return _patch_call(write)

    @app.get("/api/scenes/{scene_id}/patches/{patch_id}/frame")
    def scene_patch_frame(scene_id: str, patch_id: str, time_us: int) -> dict[str, object]:
        """The frame document of the scene with the patch applied, with each box's key."""
        scene = _patch_scene(app, scene_id)

        def read() -> dict[str, object]:
            _path, document, patch = read_patch_file(app.state.root, scene_id, patch_id)
            frames: PatchedFrames = app.state.patched_frames
            return frames.frame(scene, document, patch, time_us)

        return _patch_call(read)

    add_label_export_routes(
        app,
        scene_of=lambda scene_id: _patch_scene(app, scene_id),
        call=_patch_call,
        network=network,
    )

    @app.get(
        "/api/scenes/{scene_id}/predictions/{run_id}/box-comparison",
        response_model=BoxComparison,
    )
    def scene_box_comparison(scene_id: str, run_id: str, compare: str) -> dict[str, object]:
        """Two evaluated runs on one scene, box by box: run_id is side a, compare is side b."""
        _scene_dir(app.state.root, scene_id)
        root = _predictions_root(app)
        return _eval_view(lambda: box_comparison(root, scene_id, run_id, compare))

    @app.get("/api/scenes/{scene_id}/contribution", response_model=ContributionView)
    def scene_contribution(scene_id: str, run_id: str) -> dict[str, object]:
        """What each agent adds to the ego's result: the per-agent table of the contribution
        document beside ``run_id`` (``<predictions>/<run_id>/contribution.json``), checked
        before it is served, and this scene's part of it."""
        _scene_dir(app.state.root, scene_id)
        root = _predictions_root(app)
        return _eval_view(lambda: contribution_scene(root, run_id, scene_id))

    @app.get("/api/scenes/{scene_id}/contribution/frame", response_model=ContributionFrame)
    def scene_contribution_frame(
        scene_id: str, run_id: str, agent_id: str, time_us: int
    ) -> dict[str, object]:
        """The listed box changes of the ego's result at ``time_us`` without ``agent_id``,
        with both runs' boxes."""
        _scene_dir(app.state.root, scene_id)
        root = _predictions_root(app)
        return _eval_view(lambda: contribution_frame(root, run_id, scene_id, agent_id, time_us))

    @app.get(
        "/api/runs/{run_id}/contribution.csv",
        response_class=_CsvResponse,
        response_description="The table, with the columns of the report's --csv",
    )
    def run_contribution_csv(run_id: str) -> Response:
        """The table export of the contribution document beside ``run_id``: the columns and
        values of ``coperceive eval contribution report --csv``, with LF line ends."""
        root = _predictions_root(app)
        body = _eval_view(lambda: {"text": contribution_csv(root, run_id)})
        return _CsvResponse(content=str(body["text"]))

    @app.get(
        "/api/scenes/{scene_id}/predictions/{run_id}/features", response_model=FeatureIndexView
    )
    def scene_feature_index(scene_id: str, run_id: str) -> dict[str, object]:
        """The run's feature maps for this scene (``model run --capture-features``): which
        samples have one, why they stop, and where each frame's planes lie in the world."""
        _scene_dir(app.state.root, scene_id)
        root = _predictions_root(app)
        return _eval_view(lambda: scene_features(root, run_id, scene_id))

    @app.get(
        "/api/scenes/{scene_id}/predictions/{run_id}/features/{time_us}",
        response_class=Response,
        responses={200: {"content": {"application/octet-stream": {}}}},
    )
    def scene_feature_planes(scene_id: str, run_id: str, time_us: int) -> Response:
        """One frame's planes as bytes, in the order the index lists them, one byte per cell
        row by row; checked against the frame's own index before it is sent."""
        _scene_dir(app.state.root, scene_id)
        root = _predictions_root(app)
        planes = _eval_view(lambda: frame_planes(root, run_id, scene_id, time_us))
        return Response(content=planes, media_type="application/octet-stream")

    @app.get(
        "/api/predictions/{run_id}/failures",
        response_model=FailureMinerView,
        response_model_exclude_unset=True,
    )
    def run_failures_view(
        run_id: str, query: Annotated[FailuresQuery, Query()]
    ) -> dict[str, object]:
        """``coperceive eval failures RUN --from-scores`` with the query's flags, over the
        scenes of this library: the ranking, and with ``group_by``, ``named_list`` or
        ``against`` the failure groups and the named list. Scenes are opened only for
        the causes pose_disagreement and timing_gap, and then only their pose and box
        tables, kept per scene."""
        root = _predictions_root(app)

        def read() -> dict[str, object]:
            text = query.weights
            request = FailuresRequest(
                run_id=run_id,
                top=query.top,
                weights=FailureWeights() if text is None else failure_weights(text, "weights"),
                latency_run=query.latency_run,
                group_by=query.group_by,
                named_list=query.named_list,
                against=query.against,
                bins={
                    "distance": query.distance_bins,
                    "visibility": query.visibility_bins,
                    "pose": query.pose_bins,
                    "timing": query.timing_bins,
                },
            )
            return run_failures(app.state.root, root, request)

        return _eval_view(read)

    @app.get("/api/predictions/{run_id}/capsule", response_model=RunCapsule)
    def run_capsule(run_id: str) -> dict[str, object]:
        """The run's capsule, read only: ``<run>/capsule.json``, or for the run of an opened
        bundle its ``repro/card.json``. A file is served only as a regular file inside that
        folder, of at most 4 MiB, a repro card of version 1 or 2 of this run that
        ``coperceive repro check`` accepts; otherwise ``state`` is ``refused`` with the
        reason. Its scores are not compared with the run's. A run without one is
        ``missing``, with the command that writes one for that run (``missing_reason``)."""
        root = _predictions_root(app)
        try:
            return read_run_capsule(root, run_id, app.state.bundle_card)
        except CapsuleRouteError as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc)) from exc

    @app.get("/api/scenes/{scene_id}/payload-sizes", response_model=PayloadSizes)
    def scene_payload_sizes(scene_id: str, run_id: str | None = None) -> dict[str, object]:
        """What each agent would send per sample: its raw points as stored, its boxes, or the
        features it transmitted.

        Boxes are the run's own-sensor (``single``) output with ``run_id``, else the scene's
        annotations. Features need ``run_id``: they are the bytes in the run's
        ``transmitted.json`` for the scene, used only when it is the file whose hash
        ``run.json`` lists. Points are counted from ``point_index.parquet``; ``points.bin``
        is never read.
        """
        try:
            check_ids(scene_id, run_id)  # before any path is built from either id
            directory, points_dir = _payload_dirs(app, scene_id)
            root = None if run_id is None else _predictions_root(app)
            return measure_payloads(
                directory, scene_id, points_dir=points_dir, predictions_root=root, run_id=run_id
            )
        except PayloadError as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc)) from exc

    @app.get("/api/fault-studio/models", response_model=FaultModels)
    def fault_studio_models() -> dict[str, object]:
        """Every installed model plugin with each model's answer to "can a fault be applied
        to it, and where does a faulted run of it run", read from the manifests
        (``inputs.frame_inputs``, ``inputs.ego``, ``resources.gpu``). Runs nothing."""
        return fault_models()

    @app.post("/api/scenes/{scene_id}/fault-preview", response_model=FaultPreview)
    def scene_fault_preview(scene_id: str, body: FaultPreviewRequest) -> dict[str, object]:
        """What a fault spec does to each agent at one sample of a scene, with no model run:
        the decisions of the fault application (left out, delayed, packet lost, sent), the
        recorded and sent poses, and for each sensor where its data lies and where the sent
        pose puts it. The spec is read by the spec's own loader and echoed as its canonical
        text. A scene folder, or a table in it, that is a link is refused."""
        scene, sweeps = _preview_scene(app, scene_id)
        try:
            spec = load_perturbation(body.spec)
            manifest = None
            if body.plugin is not None:
                manifest = installed_manifest(body.plugin)
            ego = choose_ego(
                scene, manifest=manifest, model_key=body.model, ego_agent=body.ego_agent
            )
            return fault_preview(scene, body.time_us, spec, ego, sweeps)
        except (PerturbationError, PreviewError, RegistryError, ModelSpecError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RecursionError as exc:
            raise HTTPException(status_code=400, detail=_NESTED_SPEC) from exc
        except OverflowError as exc:  # the spec loader cannot turn the number into a float
            raise HTTPException(status_code=400, detail=_HUGE_SPEC) from exc

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon() -> FileResponse:
        svg = static_dir / "favicon.svg"
        if not svg.is_file():
            raise HTTPException(status_code=404, detail="favicon not found")
        return FileResponse(svg, media_type="image/svg+xml")

    @app.get("/api/scenes/{scene_id}/image")
    def scene_image(
        scene_id: str,
        time_us: int,
        agent_id: str,
        sensor_id: str,
        width: int | None = None,
        full: bool = False,
    ) -> Response:
        stats = app.state.stream_stats
        stats.begin()
        started = time.perf_counter()
        response: Response | None = None
        try:
            response = _scene_image_response(
                scene_id, time_us, agent_id, sensor_id, width=width, full=full
            )
            return response
        finally:
            body = getattr(response, "body", b"")
            stats.finish("image", started, len(body) if isinstance(body, (bytes, bytearray)) else 0)

    def _scene_image_response(
        scene_id: str,
        time_us: int,
        agent_id: str,
        sensor_id: str,
        *,
        width: int | None,
        full: bool,
    ) -> Response:
        scene, local = _view_scene(app, scene_id)
        scene_dir = local or _scene_dir(app.state.root, scene_id)
        relative = image_path(scene, time_us, agent_id, sensor_id)
        if relative is None:
            raise HTTPException(status_code=404, detail="image not found")
        if app.state.remote is not None:
            return _remote_image(app, scene_id, relative, width=width, full=full)
        # A cluster scene's preview falls back to its original, and `full` asks
        # for the original (docs/datasets/cluster-datasets.md, "Camera images").
        target: Path | None = None
        for index, candidate in enumerate(served_candidates(relative, full=full)):
            try:
                resolved = confine_media(scene_dir, candidate, app.state.media_roots)
            except ValueError as exc:
                if index == 0:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
                continue
            try:
                present = resolved.is_file()
            except OSError:
                # An over-long component or an unsearchable parent: the file is not there.
                present = False
            if present:
                target = resolved
                break
        if target is None:
            raise HTTPException(status_code=404, detail="image not found")
        if width is not None:
            # The strip and split pane ask for a display width; resizing here keeps
            # a 3 MB 1920x1080 PNG from crossing HTTP and the decoder on every tick.
            clamped = max(16, min(int(width), _THUMBNAIL_WIDTH_MAX))
            try:
                payload = _thumbnail_bytes(str(target), target.stat().st_mtime_ns, clamped)
            except (OSError, ValueError, Image.UnidentifiedImageError):
                media = _IMAGE_TYPES.get(target.suffix.lower(), "application/octet-stream")
                return FileResponse(target, media_type=media)
            return Response(content=payload, media_type="image/jpeg")
        media = _IMAGE_TYPES.get(target.suffix.lower(), "application/octet-stream")
        return FileResponse(target, media_type=media)

    @app.get("/api/scenes/{scene_id}/points")
    async def scene_points(
        scene_id: str, time_us: int, agent_id: str, sensor_id: str, request: Request
    ) -> Response:
        remote = app.state.remote
        stats = app.state.stream_stats
        stats.begin()
        started = time.perf_counter()
        served = 0
        cancelled = False
        try:
            if remote is not None:
                payload = await _remote_points(
                    app, remote, scene_id, time_us, agent_id, sensor_id, request
                )
                if payload is None:
                    # The browser went away mid-read: stop waiting for bytes that
                    # would only be dropped. The streamer finishes the read and
                    # sends no reply for it.
                    cancelled = True
                    return Response(status_code=499)
                served = len(payload)
                return Response(content=payload, media_type="application/octet-stream")
            scene, _local = await asyncio.to_thread(_view_scene, app, scene_id)
            blob = frame_points(scene, time_us, agent_id, sensor_id)
            served = len(blob)
            return Response(content=blob, media_type="application/octet-stream")
        finally:
            stats.finish("points", started, served, cancelled=cancelled)

    @app.post("/api/scenes/{scene_id}/export/rerun")
    def scene_rerun(scene_id: str) -> dict[str, object]:
        scene = _cached_scene(app, scene_id)
        # manifest.json's scene_id comes from the scene folder, which may be
        # someone else's: like every other export, only a plain name is used.
        relative = Path("exports") / f"{_export_stem(scene.scene_id, scene_id)}.rrd"
        try:
            dest = confine(app.state.root, str(relative))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        try:
            samples = export_rerun(scene, dest)
        except RerunUnavailable as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"path": relative.as_posix(), "samples": samples}

    @app.post("/api/scenes/{scene_id}/export/sequence")
    def scene_sequence(scene_id: str, body: SequenceRequest) -> dict[str, object]:
        scene = _cached_scene(app, scene_id)
        scene_dir = _scene_dir(app.state.root, scene_id)
        try:
            times = samples_in_range(list(pose_times(scene)), body.start_us, body.end_us)
            label = _export_label(body.agent_id, body.sensor_id)
            relative = _export_relative(
                scene.scene_id, label, times[0], times[-1], body.format, len(times)
            )
            dest = confine(app.state.root, relative)
            result = export_camera_sequence(
                scene,
                scene_dir,
                dest,
                agent_id=body.agent_id,
                sensor_id=body.sensor_id,
                start_us=body.start_us,
                end_us=body.end_us,
                fps=body.fps,
                width=body.width,
                height=body.height,
                format=body.format,
            )
        except SequenceNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except SequenceExportError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _export_body(app.state.root, result)

    @app.post("/api/scenes/{scene_id}/export/view")
    def scene_view(scene_id: str, body: ViewSequenceRequest) -> dict[str, object]:
        scene = _cached_scene(app, scene_id)
        try:
            frames = [_decode_frame(item) for item in body.frames_b64]
            relative = _export_relative(
                scene.scene_id, "view", body.start_us, body.end_us, body.format, len(frames)
            )
            dest = confine(app.state.root, relative)
            result = export_rendered_frames(frames, dest, fps=body.fps, format=body.format)
        except SequenceExportError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _export_body(app.state.root, result)

    @app.post("/api/scenes/{scene_id}/export/bev")
    def scene_bev(scene_id: str, body: PlotRequest) -> dict[str, object]:
        scene = _cached_scene(app, scene_id)
        try:
            when = _plot_time(scene, body.time_us)
            relative = _plot_relative(scene.scene_id, "bev", when, body.format)
            dest = confine(app.state.root, relative)
            predictions = ()
            run_id = body.run_id
            if run_id is not None:
                root = _predictions_root(app)
                rows = _eval_view(lambda: frame_rows(root, run_id, scene_id, when, compare=None))
                predictions = prediction_draws(_frame_row_list(rows))
            result = render_bev(
                scene,
                dest,
                time_us=when,
                hdmap=_scene_hdmap(app, scene),
                format=body.format,
                theme=body.theme,
                color_by=body.color_by,
                points=body.points,
                boxes=body.boxes,
                draw_map=body.map,
                box_style=body.box_style,
                hidden_classes=tuple(body.hidden_classes),
                agents=None if body.agents is None else tuple(body.agents),
                predictions=predictions,
                agent_colors=body.agent_colors,
            )
        except PlotNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PlotError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _plot_body(app.state.root, result)

    @app.post("/api/scenes/{scene_id}/export/overlay")
    def scene_overlay(scene_id: str, body: OverlayRequest) -> dict[str, object]:
        scene = _cached_scene(app, scene_id)
        scene_dir = _scene_dir(app.state.root, scene_id)
        try:
            when = _plot_time(scene, body.time_us)
            label = _export_label(body.agent_id, body.sensor_id)
            relative = _plot_relative(scene.scene_id, f"{label}-overlay", when, body.format)
            dest = confine(app.state.root, relative)
            result = render_overlay(
                scene,
                scene_dir,
                dest,
                agent_id=body.agent_id,
                sensor_id=body.sensor_id,
                time_us=when,
                format=body.format,
                theme=body.theme,
                color_by=body.color_by,
                points=body.points,
                boxes=body.boxes,
                box_style=body.box_style,
                hidden_classes=tuple(body.hidden_classes),
                agents=None if body.agents is None else tuple(body.agents),
                agent_colors=body.agent_colors,
            )
        except PlotNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (PlotError, SequenceExportError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _plot_body(app.state.root, result)

    @app.post("/api/scenes/{scene_id}/export/paper")
    def scene_paper(scene_id: str, body: PaperExportRequest) -> dict[str, object]:
        _cached_scene(app, scene_id)
        try:
            options = PaperOptions(
                decimals=body.decimals,
                bold_best=body.bold_best,
                include_counts=body.include_counts,
                metrics=tuple(body.metrics),
                qualitative=body.qualitative,
                allow_datasets=tuple(body.allow_datasets),
                capsules=body.capsules,
                capsule_base_url=body.capsule_base_url,
                agent_colors=body.agent_colors,
            )
            frames = tuple(_paper_frame(app.state.root, item) for item in body.frames)
            predictions = app.state.predictions if isinstance(app.state.predictions, Path) else None
            cards: list[Path] = []
            compare_path: Path | None = None
            degradation_path: Path | None = None
            failures_path: Path | None = None
            bookmarks_path: Path | None = None
            if predictions is not None and body.run_id:
                found = discover_sidecars(predictions, body.run_id)
                compare_path = found.get("compare.json")
                degradation_path = found.get("degradation.json")
                failures_path = found.get("failures.json")
                bookmarks_path = found.get("bookmarks.json")
                card = found.get("repro-card.json")
                if card is not None:
                    cards.append(card)
                extra = repro_card_directory(predictions, body.run_id)
                if extra is not None:
                    cards.append(extra)
            label = scene_id if _EXPORT_NAME.fullmatch(scene_id) else "scene"
            relative = f"exports/{label}-paper.zip"
            dest = confine(app.state.root, relative)
            manifest = export_paper(
                dest,
                options,
                PaperInputs(
                    run_id=body.run_id,
                    predictions_root=predictions,
                    scenes_root=app.state.root,
                    compare_path=compare_path,
                    degradation_path=degradation_path,
                    failures_path=failures_path,
                    repro_card_paths=tuple(cards),
                    bookmarks_path=bookmarks_path,
                    frames=frames,
                    against=body.against,
                    output_agent=body.agent_id,
                    output_source=body.source,
                    radius_m=body.radius_m,
                ),
            )
        except PaperAddressError as exc:
            # The panel shows this text beside its address field.
            return _json_error(400, str(exc), field="capsule_base_url")
        except PaperExportError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        notes = manifest.get("notes")
        card_ids = manifest.get("repro_card_ids")
        return {
            "path": relative,
            "notes": notes if isinstance(notes, list) else [],
            "repro_card_ids": card_ids if isinstance(card_ids, list) else [],
            **({"capsules": manifest["capsules"]} if body.capsules else {}),
        }

    @app.get("/api/scene-search/index", response_model=SceneSearchAnswer)
    def scene_search_index() -> dict[str, object]:
        """The state of the scene index of the served folder. Changes nothing."""
        return _scene_search(app, "state")

    @app.post("/api/scene-search/index", response_model=SceneSearchAnswer)
    def scene_search_build() -> dict[str, object]:
        """One time-limited step of building or updating the scene index. Ask again while
        ``build.more`` is true. While a step runs, another request is answered ``building``."""
        return _scene_search(app, "build")

    @app.post("/api/scene-search", response_model=SceneSearchAnswer)
    def scene_search(body: SceneSearchRequest) -> dict[str, object]:
        """The scenes and samples that match a query, from the index as it is: the document
        ``coperceive scenes search --json`` prints, or the mistake in the query. A search
        never builds or updates the index."""
        return _scene_search(app, "search", body.query)

    @app.post("/api/scene-search/translate", response_model=SceneQueryTranslation)
    def scene_query_translate(body: SceneQueryTranslateRequest) -> dict[str, object]:
        """The optional plain-English part of the search box: the query a language model
        on this server's computer writes for a sentence. The query is returned to be shown
        and edited; nothing is searched. Answered only by a server without a token, which
        ``coperceive serve`` runs on a loopback address only, so the model server it asks is on the
        computer that runs ``coperceive serve``."""
        if app.state.token is not None:
            raise HTTPException(status_code=400, detail=_TRANSLATE_REFUSED)
        # Imported here: no other route loads the model client.
        from coperceive.search.llm import translation

        return translation(body.sentence, body.endpoint, body.model).to_json()

    @app.get("/api/dataset-stats", response_model=DatasetStatsList)
    def dataset_stats_list() -> dict[str, object]:
        """The statistics documents of the served folder and of each folder directly in it:
        what ``coperceive dataset app ROOT list`` prints. Changes nothing."""
        return _dataset_report(app, "list", [])

    @app.post("/api/dataset-stats/report", response_model=DatasetReport)
    def dataset_stats_report(body: DatasetReportRequest) -> dict[str, object]:
        """The report of the chosen documents, or why there is none: what ``coperceive
        dataset app ROOT report --folder=...`` prints. Reads the documents only."""
        return _dataset_report(app, "report", body.folders)

    @app.get("/api/files")
    def files(path: str) -> FileResponse:
        try:
            target = confine(app.state.root, path)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not target.is_file():
            raise HTTPException(status_code=404, detail="not a file")
        return FileResponse(target)

    if (static_dir / "index.html").is_file():
        app.mount("/", StaticFiles(directory=static_dir, html=True), name="static")
    else:
        # A source checkout has no built viewer (coperceive/app/static is built,
        # not committed). Keep the API usable and say what to run instead of a
        # bare 404 on the page.
        @app.get("/", include_in_schema=False)
        def missing_viewer() -> HTMLResponse:
            return HTMLResponse(_MISSING_VIEWER_PAGE)

        @app.get("/index.html", include_in_schema=False)
        def missing_viewer_index() -> HTMLResponse:
            return HTMLResponse(_MISSING_VIEWER_PAGE)

    return app


async def _remote_points(
    app: FastAPI,
    remote: RemoteScenes,
    scene_id: str,
    time_us: int,
    agent_id: str,
    sensor_id: str,
    request: Request,
) -> bytes | None:
    """The remote sweep as world points; None when the browser disconnected mid-read."""
    token = remote.client.token()

    def read() -> bytes:
        # One thread hop for the whole request: the scene is cached after the
        # first frame, so the sweep read dominates and is the part cancellable.
        scene = _cached_scene(app, scene_id)
        sweep = _remote_call(lambda: remote.sweeps(scene_id)).get((agent_id, sensor_id, time_us))
        if sweep is None:
            return b""
        data = _remote_call(lambda: remote.sweep_bytes(scene_id, sweep, token=token))
        cloud = PointCloud(agent_id, sensor_id, time_us, sweep.count, data)
        return world_points(scene, cloud)

    worker: asyncio.Future[bytes] = asyncio.ensure_future(asyncio.to_thread(read))
    while True:
        done, _ = await asyncio.wait({worker}, timeout=_DISCONNECT_POLL_S)
        if worker in done:
            return worker.result()
        if await request.is_disconnected():
            # Best effort: the queued read is skipped, an in-flight one finishes
            # on the cluster side but its reply is dropped.
            token.cancel()
            retired, _ = await asyncio.wait({worker}, timeout=_DISCONNECT_CANCEL_WAIT_S)
            if worker not in retired:
                worker.add_done_callback(_consume_worker)
            elif not worker.cancelled():
                worker.exception()  # not served: retire it without logging
            return None


def _consume_worker(future: asyncio.Future[bytes]) -> None:
    """Read a not-served worker's exception so it is not reported as unretrieved."""
    if not future.cancelled():
        future.exception()


def _images_staged(app: FastAPI, scene: Scene, scene_dir: Path) -> bool | None:
    """Whether any recorded image file is present. ``None`` when the scene records no
    images. The table is sensor-major, so the sample is the first, middle and last row
    of each camera (at most 48 rows in all); a path the OS refuses to stat counts as
    absent rather than failing the summary."""
    rows = scene.images
    if not rows:
        return None
    by_camera: dict[tuple[str, str], list[int]] = {}
    for index, image in enumerate(rows):
        by_camera.setdefault((image.agent_id, image.sensor_id), []).append(index)
    picks: list[int] = []
    for indices in by_camera.values():
        picks.extend({indices[0], indices[len(indices) // 2], indices[-1]})
    for index in sorted(set(picks))[:48]:
        for candidate in served_candidates(rows[index].path, full=False):
            try:
                if confine_media(scene_dir, candidate, app.state.media_roots).is_file():
                    return True
            except (ValueError, OSError):
                continue
    return False


class _SceneCache:
    """One decoded scene. The viewer re-reads when the path or its tables change
    (a camera-image mode switch rewrites images.parquet in place)."""

    def __init__(self) -> None:
        self.path: Path | None = None
        self.signature: tuple[int, ...] = ()
        self.scene: Scene | None = None

    @staticmethod
    def _signature(path: Path) -> tuple[int, ...]:
        stamps: list[int] = []
        for name in ("manifest.json", "COMPLETE.json", "images.parquet"):
            try:
                stamps.append((path / name).stat().st_mtime_ns)
            except OSError:
                stamps.append(0)
        return tuple(stamps)

    def load(self, path: Path, *, points: bool = True) -> Scene:
        resolved = path.resolve()
        signature = self._signature(resolved)
        if self.scene is None or self.path != resolved or self.signature != signature:
            self.scene = read_scene(resolved, points=points)
            self.path = resolved
            self.signature = signature
        if self.scene is None:
            raise FileNotFoundError(resolved)
        return self.scene


def _scene_dir(root: Path, scene_id: str) -> Path:
    if (
        scene_id == ""
        or "/" in scene_id
        or "\\" in scene_id
        or ".." in scene_id
        or scene_id.endswith(".partial")
    ):
        raise HTTPException(status_code=400, detail="bad scene id")
    if (root / "manifest.json").is_file() and (root / "COMPLETE.json").is_file():
        if scene_id in (root.name, ".", ""):
            return root
        try:
            loaded = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and loaded.get("scene_id") == scene_id:
                return root
        except Exception:
            pass
    try:
        # A NUL byte makes resolve() raise ValueError; an over-long name makes
        # the stat raise OSError. Both are a bad id, not a server error.
        path = (root / scene_id).resolve()
        path.relative_to(root)
        present = (path / "manifest.json").is_file() and (path / "COMPLETE.json").is_file()
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=400, detail="bad scene id") from exc
    if not present:
        raise HTTPException(status_code=404, detail="scene not found")
    return path


def _cached_scene(app: FastAPI, scene_id: str) -> Scene:
    remote = app.state.remote
    if remote is not None:
        if _scene_id_refused(scene_id):
            raise HTTPException(status_code=400, detail="bad scene id")
        local = _remote_call(lambda: remote.ensure(scene_id))
        if local is None:
            raise HTTPException(status_code=404, detail="scene not found")
        return app.state.scene_cache.load(local, points=False)  # type: ignore[no-any-return]
    path = _scene_dir(app.state.root, scene_id)
    cache = app.state.scene_cache
    return cache.load(path)  # type: ignore[no-any-return]


def _patches_unavailable(app: FastAPI) -> str | None:
    """Why this app keeps no annotation patches, or None where it does."""
    if app.state.remote is not None:
        return (
            "Annotation patches are kept beside scenes on this computer, and these scenes are "
            "read from a cluster through a local cache, where a patch would be lost with the "
            "cache. On the cluster, `coperceive patches new --patches DIR` keeps one in a "
            "folder of your own, and `coperceive patches export` writes the corrected labels "
            "where the raw dataset is."
        )
    if app.state.bundle_info is not None:
        return (
            "This is an opened result bundle, which is read-only, so no patch can be kept "
            "beside its scenes. Open the dataset's own scenes folder to edit its boxes."
        )
    if (app.state.root / "manifest.json").is_file():
        return (
            "The app serves one scene folder, not a folder of scenes, so there is no place "
            "beside the scene for its patches. Open the folder that holds the scene folder."
        )
    return None


def _patch_scene(app: FastAPI, scene_id: str) -> Scene:
    """The cached scene whose patches a route reads or writes: a real folder named by its
    scene id directly inside the scenes folder (never a link), in an app that keeps patches."""
    reason = _patches_unavailable(app)
    if reason is not None:
        raise HTTPException(status_code=400, detail=reason)
    _scene_dir(app.state.root, scene_id)  # 400 for a bad id, 404 for a missing scene
    try:
        scene_path(app.state.root, scene_id)
    except ScenePathError as exc:
        raise HTTPException(
            status_code=400,
            detail=f"{exc}. Patches are kept only for a scene whose folder is a real folder "
            "in the scenes folder, never a link.",
        ) from exc
    scene = _cached_scene(app, scene_id)
    if scene.scene_id != scene_id:
        raise HTTPException(
            status_code=400,
            detail=f"the scene in folder {scene_id!r} records the scene id {scene.scene_id!r}, "
            "so a patch of it could not be found again by its id. Name the folder after the "
            "scene id, or prepare the scene again.",
        )
    return scene


def _library_folder(app: FastAPI, scene_id: str, patch_id: str | None) -> Path:
    """The folder of a scene to rank, as the command names it, in an app that keeps patches."""
    reason = _patches_unavailable(app)
    if reason is not None:
        raise HTTPException(status_code=400, detail=reason)
    problem = None if patch_id is None else patch_id_problem(patch_id)
    if problem is not None:
        raise HTTPException(
            status_code=400, detail=f"{patch_id!r} cannot be a patch id: it {problem}."
        )
    folder = cast(Path, app.state.root) / scene_id
    try:
        _scene_dir(app.state.root, scene_id)  # 400 for a bad id, 404 for a missing scene
    except HTTPException as exc:
        if exc.status_code == 400 and not _scene_id_refused(scene_id) and os.path.islink(folder):
            raise HTTPException(
                status_code=400,
                detail="this scene's folder is a link to a place outside the scenes folder, "
                "which the app does not read. Put the scene's own folder there instead, or "
                "rank it with `coperceive patches queue`, which follows such a link.",
            ) from exc
        raise
    return folder


def _patch_call(action: Callable[[], dict[str, object]]) -> dict[str, object]:
    """Run a patch read or write: no such patch is 404, a conflict 409, any other refusal 400."""
    try:
        return action()
    except PatchMissing as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PatchConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except PatchError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _append(
    app: FastAPI, scene_id: str, patch_id: str, entry: dict[str, object], expected: int
) -> dict[str, object]:
    scene = _patch_scene(app, scene_id)

    def write() -> dict[str, object]:
        document, patch = append_entry(
            app.state.root, scene, patch_id, entry, expected_entries=expected
        )
        return history_view(scene_id, document, patch)

    return _patch_call(write)


#: Makes a plan from a patched scene, its boxes' keys and the scene's dataset.
_Planner = Callable[[PatchedScene, tuple[BoxKey, ...], str | None], Plan]


def _copy(agent_id: str, time_us: int, key: dict[str, str], keep: bool | None) -> _Planner:
    return lambda patched, keys, dataset: copy_plan(
        patched, keys, agent_id, time_us, box_key(key), keep_track_id=keep, dataset=dataset
    )


def _fill(agent_id: str, track_id: str, start_us: int, end_us: int) -> _Planner:
    return lambda patched, keys, dataset: fill_plan(
        patched, keys, agent_id, track_id, start_us, end_us, dataset=dataset
    )


def _patched(
    app: FastAPI, scene: Scene, patch_id: str, expected: int | None = None
) -> tuple[Patch, PatchedScene, tuple[BoxKey, ...]]:
    """The patch as its file is now, and the scene with it applied. With ``expected`` a log
    of another length is a conflict before anything is planned."""
    _path, document, patch = read_patch_file(app.state.root, scene.scene_id, patch_id)
    if expected is not None:
        check_unchanged(patch_id, len(patch.history), expected)
    frames: PatchedFrames = app.state.patched_frames
    return patch, *frames.patched(scene, document, patch)


def _queue(app: FastAPI, scene: Scene, patch_id: str, expected: int | None = None) -> ReviewQueue:
    patch, patched, keys = _patched(app, scene, patch_id, expected)
    adapter = adapter_name(_scene_dir(app.state.root, scene.scene_id))
    queues: ReviewQueues = app.state.review_queues
    analysis = queues.analysis(scene, patch, (patched, keys), _LIMITS, adapter)
    return review_queue(analysis, patch)


def _planned(
    app: FastAPI, scene: Scene, patch_id: str, make: _Planner, expected: int | None = None
) -> tuple[Patch, Plan]:
    patch, patched, keys = _patched(app, scene, patch_id, expected)
    dataset = dataset_of(scene, adapter_name(_scene_dir(app.state.root, scene.scene_id)))
    return patch, make(patched, keys, dataset)


def _suggested(
    app: FastAPI, scene: Scene, patch_id: str, ask: Ask, expected: int | None = None
) -> tuple[Patch, Suggestions]:
    root = app.state.predictions
    if not isinstance(root, Path):
        raise PatchError(
            "this app was opened without a folder of runs, so there are no predictions to "
            "suggest. Open the scenes with their predictions folder."
        )
    patch, patched, keys = _patched(app, scene, patch_id, expected)
    return patch, suggest(patched, keys, patch, scene, root, ask)


def _plan(app: FastAPI, scene_id: str, patch_id: str, make: _Planner) -> dict[str, object]:
    scene = _patch_scene(app, scene_id)
    return _patch_call(lambda: plan_view(scene_id, *_planned(app, scene, patch_id, make)))


def _append_plan(
    app: FastAPI,
    scene_id: str,
    patch_id: str,
    make: _Planner,
    body: PatchCopyRequest | PatchFillRequest,
    *,
    agents: list[str] | None = None,
) -> dict[str, object]:
    """Append the boxes of a plan made now as one step, if the log is still the client's."""
    scene = _patch_scene(app, scene_id)

    def write() -> dict[str, object]:
        expected = body.expected_entries
        _patch, plan = _planned(app, scene, patch_id, make, expected)
        edits = plan_edits(plan, agents=agents, note=body.note)
        document, patch = append_step(
            app.state.root, scene, patch_id, edits, expected_entries=expected
        )
        return history_view(scene_id, document, patch)

    return _patch_call(write)


def _scene_id_refused(scene_id: str) -> bool:
    return (
        scene_id in {"", ".", ".."}
        or "/" in scene_id
        or "\\" in scene_id
        or ".." in scene_id
        or "\x00" in scene_id
        or scene_id.endswith(".partial")
    )


def _remote_call(read):  # type: ignore[no-untyped-def]
    """A read over the SSH stream: refused paths are 400, a lost connection 503."""
    try:
        return read()
    except StreamRefused as exc:
        raise HTTPException(status_code=404 if exc.missing else 400, detail=str(exc)) from exc
    except StreamUnavailable as exc:
        raise HTTPException(
            status_code=503, detail=f"The cluster connection is not answering: {exc}"
        ) from exc


def _remote_images_staged(app: FastAPI, scene: Scene, scene_id: str) -> bool | None:
    """Whether the first recorded image of the scene can be read over the stream."""
    if not scene.images:
        return None
    first = scene.images[0].path
    for candidate in served_candidates(first, full=False):
        try:
            header = app.state.remote.client.stat(f"{scene_id}/{candidate}")
        except (StreamRefused, StreamUnavailable):
            continue
        if header.get("exists") and header.get("is_file"):
            return True
    return False


def _remote_image(
    app: FastAPI, scene_id: str, relative: str, *, width: int | None, full: bool
) -> Response:
    remote = app.state.remote
    data: bytes | None = None
    chosen = relative
    for index, candidate in enumerate(served_candidates(relative, full=full)):
        try:
            data = remote.file_bytes(scene_id, candidate)
        except StreamRefused as exc:
            if index == 0:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            continue
        except StreamUnavailable as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        if data is not None:
            chosen = candidate
            break
    if data is None:
        raise HTTPException(status_code=404, detail="image not found")
    suffix = Path(chosen).suffix.lower()
    if width is not None:
        clamped = max(16, min(int(width), _THUMBNAIL_WIDTH_MAX))
        try:
            with open_image(io.BytesIO(data)) as image:
                image.draft("RGB", (clamped, clamped))
                frame = image.convert("RGB")
                if frame.width > clamped:
                    frame = frame.resize(
                        (clamped, max(1, round(frame.height * clamped / frame.width)))
                    )
                out = io.BytesIO()
                frame.save(out, "JPEG", quality=80)
            return Response(content=out.getvalue(), media_type="image/jpeg")
        except (OSError, ValueError, Image.UnidentifiedImageError):
            pass
    return Response(content=data, media_type=_IMAGE_TYPES.get(suffix, "application/octet-stream"))


def _load_bundle_info(path: str | Path | None) -> dict[str, object] | None:
    """The opened bundle's ``open.json``, or None when the app is not serving a bundle.

    An unreadable or older report is not a server error: the viewer simply has
    no bundle note, which is the same as any dataset root.
    """
    if path is None:
        return None
    try:
        payload: object = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict) or payload.get("schema") != "coperceive-bundle-open":
        return None
    return dict(payload)


def _bundle_scene_view(app: FastAPI, scene_id: str) -> dict[str, object] | None:
    """The opened bundle's sensor decision for one scene, if it names that scene."""
    info = getattr(app.state, "bundle_info", None)
    if not isinstance(info, dict):
        return None
    dataset = info.get("dataset")
    dataset = dataset if isinstance(dataset, dict) else {}
    scenes = info.get("scenes")
    if not isinstance(scenes, list):
        return None
    for row in scenes:
        if not isinstance(row, dict) or row.get("scene_id") != scene_id:
            continue
        licence = dataset.get("licence")
        return {
            "sensor_data": row.get("sensor_data", "omitted"),
            "dataset": dataset.get("label") or dataset.get("id"),
            "licence": licence if isinstance(licence, str) else None,
            "label": row.get("label"),
            "note": row.get("note"),
            "local_copy": row.get("local_copy"),
            "title": info.get("title"),
            "run_id": info.get("run_id"),
            "rerun_command": info.get("rerun_command"),
        }
    return None


def _bundle_local_scene(app: FastAPI, scene_id: str) -> Path | None:
    """A local-copy bundle reads sensors from the recipient's own scene, in place.

    ``open.json`` records the path only after ``open_bundle`` checked it resolves
    inside a library root. Here it must still be an absolute scene folder with
    the same scene id, outside the served bundle, and still resolve inside one
    of the library roots ``open.json`` records (a link swapped in since is refused).
    """
    view = _bundle_scene_view(app, scene_id)
    if view is None or view.get("sensor_data") != "local-copy":
        return None
    raw = view.get("local_copy")
    if not isinstance(raw, str) or not raw or not Path(raw).is_absolute():
        return None
    try:
        resolved = Path(raw).resolve(strict=True)
        manifest = json.loads((resolved / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(manifest, dict) or manifest.get("scene_id") != scene_id:
        return None
    if resolved.is_relative_to(app.state.root):
        return None
    info = app.state.bundle_info
    recorded = info.get("library_roots") if isinstance(info, dict) else None
    roots: list[Path] = []
    for item in recorded if isinstance(recorded, list) else []:
        if isinstance(item, str) and Path(item).is_absolute():
            try:
                roots.append(Path(item).resolve(strict=True))
            except OSError:
                continue
    if not any(resolved.is_relative_to(root) for root in roots):
        return None
    return resolved


def _view_scene(app: FastAPI, scene_id: str) -> tuple[Scene, Path | None]:
    """The scene the viewer shows, and the folder its sensor files come from.

    For a bundle whose sensor data comes from the recipient's local copy, the
    bundle stays the source of truth: its poses, boxes and frames, with only the
    local copy's LiDAR sweeps and camera rows at those frames. Otherwise this is
    the cached scene, with ``None`` (the scene's own folder).
    """
    scene = _cached_scene(app, scene_id)
    local = _bundle_local_scene(app, scene_id)
    if local is None:
        return scene, None
    sensors: Scene = app.state.bundle_local_cache.load(local)
    times = {pose.time_us for agent in scene.agents for pose in agent.poses}
    merged = dataclasses.replace(
        scene,
        point_clouds=tuple(cloud for cloud in sensors.point_clouds if cloud.time_us in times),
        images=tuple(image for image in sensors.images if image.time_us in times),
    )
    return merged, local


_TRANSLATE_REFUSED = (
    "Plain English is translated only by a server that runs without a token, which listens "
    "on a loopback address only. This server has a token, so it may run on another computer, "
    "and the model server it would ask would not be yours. Write the query yourself, or run "
    "`coperceive scenes translate` on your own computer."
)


def _scene_search(app: FastAPI, request: str, query: str = "") -> dict[str, object]:
    """One answer of ``coperceive.search.service`` about the served folder."""
    if app.state.remote is not None or app.state.bundle_info is not None:
        raise HTTPException(
            status_code=400,
            detail=(
                "Scene search reads a folder of prepared scenes on this computer. A cluster "
                "dataset viewed over SSH and an opened result bundle have no scene index; "
                "open a local folder of scenes to search it."
            ),
        )
    lock: threading.Lock = app.state.scene_index_lock
    if request == "build":
        if lock.acquire(blocking=False):
            try:
                return scene_search_answer(app.state.root, "build")
            finally:
                lock.release()
        request = "state"  # a step is running: say so, and build nothing
    body = scene_search_answer(app.state.root, request, query)
    index = body["index"]
    if lock.locked() and isinstance(index, dict):
        body["index"] = {**index, "state": "building"}
    return body


def _dataset_report(app: FastAPI, request: str, folders: list[str]) -> dict[str, object]:
    """One answer of ``coperceive.dataset_stats.app`` about the served folder."""
    if app.state.remote is not None or app.state.bundle_info is not None:
        raise HTTPException(
            status_code=400,
            detail=(
                "The dataset report reads statistics documents in a folder on this computer. "
                "A cluster dataset viewed over SSH and an opened result bundle have none; run "
                "`coperceive dataset stats` where the scenes are and open that folder."
            ),
        )
    try:
        return dataset_report_answer(app.state.root, request, folders)
    except DatasetStatsError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


_NESTED_SPEC = (
    "The fault spec is nested too deeply to read. Write it as one JSON object whose agents "
    "block holds one object per agent, as in the perturbation spec."
)
_HUGE_SPEC = (
    "The fault spec holds a number too large to use (beyond the range of floating-point "
    "numbers). Use smaller values."
)

# The files of a scene folder the fault preview reads, by suffix (manifest.json and the other
# JSON files, the parquet tables, points.bin): none of them may be a link.
_PREVIEW_TABLE_SUFFIXES = (".json", ".parquet", ".bin")


def _preview_scene(app: FastAPI, scene_id: str) -> tuple[Scene, Sweeps]:
    """The scene of a fault preview and the point count of each of its recorded sweeps.

    A local scene is one of the served folder's own: the scene folder, and the files of it
    the preview reads, must not be links (a link is refused even when it points inside the
    served folder). A cluster scene viewed over SSH is read from its mirror, and its sweeps
    from the stream's point index.
    """
    remote = app.state.remote
    if remote is not None:
        scene = _cached_scene(app, scene_id)
        index = _remote_call(lambda: remote.sweeps(scene_id))
        return scene, {key: sweep.count for key, sweep in index.items()}
    root: Path = app.state.root
    directory = _scene_dir(root, scene_id)
    named = root / scene_id
    try:
        linked = directory != root and named.is_symlink()
        if not linked:
            linked = any(
                child.is_symlink() and child.suffix in _PREVIEW_TABLE_SUFFIXES
                for child in directory.iterdir()
            )
    except OSError as exc:
        raise HTTPException(status_code=400, detail="bad scene id") from exc
    if linked:
        raise HTTPException(
            status_code=400,
            detail=(
                f"scene {scene_id!r} is reached through a link, or a table in it is a link. "
                "The fault preview reads only scene folders that lie in the served folder "
                "itself: replace the link with the folder or file, or serve the folder it "
                "points to."
            ),
        )
    scene, _local = _view_scene(app, scene_id)
    return scene, {(c.agent_id, c.sensor_id, c.time_us): c.count for c in scene.point_clouds}


def _payload_dirs(app: FastAPI, scene_id: str) -> tuple[Path, Path]:
    """The folder of the scene's tables, and the folder whose point index counts its sweeps
    (a bundle that reads sensors from the recipient's own copy counts that copy's)."""
    remote = app.state.remote
    if remote is not None:
        if _scene_id_refused(scene_id):
            raise HTTPException(status_code=400, detail="bad scene id")
        mirrored = _remote_call(lambda: remote.ensure(scene_id))
        if mirrored is None:
            raise HTTPException(status_code=404, detail="scene not found")
        return Path(mirrored), Path(mirrored)
    directory = _scene_dir(app.state.root, scene_id)
    return directory, _bundle_local_scene(app, scene_id) or directory


def _disagreement_view(
    app: FastAPI, scene: Scene, adapter: str | None, limits: DisagreementThresholds
) -> SceneView:
    """The analysis of the cached scene, computed once per scene, adapter and thresholds:
    the viewer asks again at every sample. Keyed by the scene cache's path and file
    signature (the times of manifest.json, COMPLETE.json and images.parquet), so it is
    refreshed exactly when the scene cache reads the scene again, and no old scene is kept
    alive. The routes run in a thread pool and playback asks at every sample, so the
    analysis runs under a lock: a request that arrives while it runs waits and then reads
    the stored answer instead of starting a second analysis."""
    cache = app.state.scene_cache
    # Path and signature first: the scene cache sets its scene before them, so if another
    # request has loaded another scene since, the check below fails and nothing is stored
    # under that scene's key.
    path, signature = cache.path, cache.signature
    key = (path, signature, adapter, limits) if cache.scene is scene else None
    with app.state.disagreement_lock:
        held = app.state.disagreement
        if key is not None and isinstance(held, tuple) and held[0] == key:
            return cast(SceneView, held[1])
        view = SceneView.of(scene, limits, adapter)
        if key is not None:
            app.state.disagreement = (key, view)
        return view


_Read = TypeVar("_Read")


def _predictions_root(app: FastAPI) -> Path:
    root = app.state.predictions
    if not isinstance(root, Path):
        raise HTTPException(status_code=404, detail="no predictions root")
    return root


def _eval_view(read: Callable[[], _Read]) -> _Read:
    """Run one ``coperceive.evalview`` read (or a feature-map read); its errors become HTTP
    statuses."""
    try:
        return read()
    except EvalViewError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    except CoperceiveError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (ValueError, OSError) as exc:
        # An id that passed the name rule but not the OS (NUL byte, over-long).
        raise HTTPException(status_code=400, detail=f"bad id: {exc}") from exc


def _frame_row_list(body: dict[str, object]) -> list[dict[str, object]]:
    rows = body.get("rows")
    return rows if isinstance(rows, list) else []


def _maps_root(root: Path, maps: str | Path | None) -> Path | None:
    if maps is None:
        candidate = (root / "maps").resolve()
        return candidate if candidate.is_dir() else None
    return Path(maps).resolve()


def _scene_hdmap(app: FastAPI, scene: Scene) -> HdMap | None:
    maps = app.state.maps
    if not isinstance(maps, Path):
        return None
    name = scene_map_name(scene)
    if name is None:
        return None
    cache = app.state.map_cache
    if isinstance(cache, dict) and name in cache:
        found = cache[name]
        return found if isinstance(found, HdMap) else None
    try:
        directory = find_map(maps, name)
    except ValueError:
        if isinstance(cache, dict):
            cache[name] = None
        return None
    if directory is None:
        if isinstance(cache, dict):
            cache[name] = None
        return None
    hdmap = load_map(directory)
    if isinstance(cache, dict):
        cache[name] = hdmap
    return hdmap


def _map_summary(app: FastAPI, scene: Scene) -> dict[str, object]:
    name = scene_map_name(scene)
    hdmap = _scene_hdmap(app, scene)
    if hdmap is None:
        return {"map_name": name, "available": False}
    counts: dict[str, int] = {}
    for item in hdmap.polylines:
        counts[item.layer] = counts.get(item.layer, 0) + 1
    return {
        "map_name": hdmap.map_name,
        "available": True,
        "alignment_measured": hdmap.world_from_opendrive.measured,
        "sample_step_m": hdmap.sample_step_m,
        "layers": counts,
    }


def _export_stem(*names: str) -> str:
    """The first of ``names`` that is a plain export name, else ``scene``."""
    for name in names:
        if _EXPORT_NAME.fullmatch(name):
            return name
    return "scene"


def _open_jobs_db(path: Path) -> sqlite3.Connection:
    try:
        return open_db(path)
    except JobsDatabaseError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _export_label(agent_id: str, sensor_id: str) -> str:
    if _EXPORT_NAME.fullmatch(agent_id) is None or _EXPORT_NAME.fullmatch(sensor_id) is None:
        raise SequenceExportError("agent and sensor ids must be letters, digits, '_' or '-'")
    return f"{agent_id}-{sensor_id}"


def _export_relative(
    scene_id: str,
    label: str,
    start_us: int,
    end_us: int,
    fmt: str,
    count: int,
) -> str:
    if fmt not in FORMATS:
        raise SequenceExportError("format must be mp4, gif, or png")
    if _EXPORT_NAME.fullmatch(scene_id) is None or _EXPORT_NAME.fullmatch(label) is None:
        raise SequenceExportError("bad export name")
    stem = f"{scene_id}-{label}-{start_us}-{end_us}"
    if fmt == "png" and count != 1:
        return f"exports/{stem}"
    return f"exports/{stem}.{fmt}"


def _decode_frame(item: str) -> bytes:
    try:
        return base64.b64decode(item, validate=True)
    except Exception as exc:
        raise SequenceExportError("a frame is not base64") from exc


def _paper_frame(root: Path, item: PaperFrameIn) -> PaperFrame:
    """One qualitative frame. The dataset id comes from the scene on disk."""
    directory = _scene_dir(root, item.scene_id)
    if item.time_us < 0:
        raise PaperExportError("bad sample time")
    return PaperFrame(
        scene_dir=directory,
        scene_id=item.scene_id,
        time_us=item.time_us,
        agent_id=item.agent_id,
        sensor_id=item.sensor_id,
        dataset_id=resolve_dataset_id(directory),
    )


def _plot_time(scene: Scene, time_us: int | None) -> int:
    times = pose_times(scene)
    if time_us is None:
        if not times:
            raise PlotError("scene has no pose times")
        return times[0]
    return time_us


def _plot_relative(scene_id: str, label: str, time_us: int, fmt: str) -> str:
    if fmt not in {"png", "svg"}:
        raise PlotError("format must be png or svg")
    if time_us < 0:
        raise PlotError("bad sample time")
    if _EXPORT_NAME.fullmatch(scene_id) is None or _EXPORT_NAME.fullmatch(label) is None:
        raise PlotError("bad export name")
    return f"exports/{scene_id}-{label}-{time_us}.{fmt}"


def _plot_body(root: Path, result: PlotResult) -> dict[str, object]:
    relative = result.dest.resolve().relative_to(root.resolve())
    return {
        "path": relative.as_posix(),
        "format": result.format,
        "time_us": result.time_us,
        "width": result.width,
        "height": result.height,
        "map_drawn": result.map_drawn,
        "points": result.points,
        "boxes": result.boxes,
        "predictions": result.predictions,
    }


def _export_body(root: Path, result: SequenceExport) -> dict[str, object]:
    relative = result.dest.resolve().relative_to(root.resolve())
    return {
        "path": relative.as_posix(),
        "frames": result.frames,
        "width": result.width,
        "height": result.height,
        "fps": result.fps,
        "format": result.format,
    }


def _json_error(status: int, detail: str, **more: str):
    from fastapi.responses import JSONResponse

    return JSONResponse(status_code=status, content={"detail": detail, **more})


async def _event_stream(db_path: Path) -> AsyncIterator[str]:
    seen = 0
    for _ in range(3):
        conn = open_db(db_path)
        try:
            rows = list_jobs(conn)
        finally:
            conn.close()
        if len(rows) != seen:
            seen = len(rows)
            yield f"data: {json.dumps(rows)}\n\n"
        else:
            yield "data: []\n\n"
        await asyncio.sleep(0.01)
