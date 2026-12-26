# SPDX-License-Identifier: Apache-2.0
"""``GET /api/predictions/{run_id}/capsule``: a run's capsule for the viewer, read only.

The capsules are the synthetic one of ``tests/test_repro_capsule.py`` with the run id of
the test's own run, or are written by the commands the route shows for a run made here with
the fake plugin on a synthetic scene (planned with ``model run --slurm``, nothing is
submitted); no name, hash or score comes from a real run.
"""

from __future__ import annotations

import getpass
import hashlib
import json
import os
import shlex
import shutil
import socket
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
from coperceive.app.capsule_models import RunCapsule
from coperceive.app.server import create_app
from coperceive.cli import build_parser, main
from coperceive.evaluation.config import DEFAULT_CONFIG
from coperceive.evaluation.evaluate import evaluate_run
from coperceive.evaluation.predictions import write_run
from coperceive.repro.capsule import card_id, experiment_id
from coperceive.repro.export import (
    ExportRequest,
    card_text,
    check_card,
    export_card,
    version_1_card_id,
)
from coperceive.repro.run_capsule import (
    MAX_DEPTH,
    SERVE_LIMIT,
    MissingReason,
    bundle_card,
    capsule_bytes,
    make_command,
    read_run_capsule,
)
from coperceive.store import write_scene
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.cooperative import cooperative_scene
from tests.eval_fixture import synthetic_predictions
from tests.fake_model_plugin import MANIFEST as FAKE
from tests.test_repro_capsule import capsule as synthetic_capsule

RUN = "fusion-run"
TOKEN = "secret"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
MODEL_RUN = "model-run"
CHECKPOINT_MANIFEST = FAKE.with_name("model-checkpoint.yaml")
REASONS: tuple[MissingReason, ...] = ("job_spec", "no_job_spec", "no_provenance")
AWKWARD_RUN_IDS = (
    "plain-run",
    "run with spaces",
    "it's a run",
    "cost-$HOME",
    "back`tick`",
    "-leading-dash",
    "sc\u00e8ne-\u00e9t\u00e9",
)


def _pinned_home() -> Path:
    return Path("/home/zz9999")


@pytest.fixture(autouse=True)
def fixed_runtime_markers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin what the card check's leak scan takes from the machine that runs it, so the
    account or host name of this machine never decides a test."""
    monkeypatch.setattr(getpass, "getuser", lambda: "zz9999")
    monkeypatch.setattr(socket, "gethostname", lambda: "node042.cluster.example")
    monkeypatch.setattr(socket, "getfqdn", lambda: "node042.cluster.example")
    monkeypatch.setattr(Path, "home", staticmethod(_pinned_home))
    monkeypatch.setenv("USER", "zz9999")
    monkeypatch.setenv("LOGNAME", "zz9999")


def capsule_of(run_id: str) -> dict[str, Any]:
    """The synthetic capsule, made the capsule of ``run_id``: both ids stamped again."""
    document = synthetic_capsule()
    document["run"]["run_id"] = run_id
    document["job"]["run_id"] = run_id
    document["experiment"]["id"] = experiment_id(document["experiment"])
    document["id"] = card_id(document)
    assert check_card(document) == []
    return document


def _write_run(predictions: Path, run_id: str, provenance: dict[str, object] | None = None) -> Path:
    scene = cooperative_scene()
    meta, boxes = synthetic_predictions(scene)
    write_run(predictions, run_id, replace(meta, run_id=run_id, provenance=provenance), boxes)
    return predictions / run_id


def _scenes(base: Path) -> Path:
    scene = cooperative_scene()
    write_scene(scene, base / "scenes" / scene.scene_id)
    return base / "scenes"


def _test_client(app: FastAPI) -> Any:
    # Any on purpose: without httpx's types in the environment the client's methods are
    # unknown to the type checker, and the tests below only read status and JSON.
    return TestClient(app)


def _client(base: Path) -> Any:
    return _test_client(create_app(root=_scenes(base), token=TOKEN, predictions=base / "p"))


def _get(client: Any, run_id: str) -> Any:
    return client.get(f"/api/predictions/{quote(run_id, safe='')}/capsule", headers=AUTH)


@pytest.fixture
def base(tmp_path: Path) -> Path:
    _write_run(tmp_path / "p", RUN)
    return tmp_path


def _listing(root: Path) -> list[tuple[str, int, int]]:
    files = sorted(path for path in root.rglob("*") if path.is_file() or path.is_symlink())
    return [(str(path), path.lstat().st_size, path.lstat().st_mtime_ns) for path in files]


# --- served -----------------------------------------------------------------------------


def test_the_capsule_of_the_run_is_served_as_the_file_holds_it(base: Path) -> None:
    text = card_text(capsule_of(RUN))
    (base / "p" / RUN / "capsule.json").write_text(text, encoding="utf-8")
    client = _client(base)
    before = _listing(base)
    answer = _get(client, RUN)
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["state"] == "present"
    assert body["source"] == "run"
    assert body["capsule"] == json.loads(text)
    assert body["schema_version"] == 2
    assert body["sha256"] == hashlib.sha256(text.encode("utf-8")).hexdigest()
    assert body["size_bytes"] == len(text.encode("utf-8"))
    assert body["problem"] is None and body["command"] is None
    assert _listing(base) == before  # nothing written, nothing touched
    assert RunCapsule.model_validate(body).model_dump() == body


def test_the_route_is_declared_with_its_model_and_behind_the_token(base: Path) -> None:
    client = _client(base)
    assert client.get(f"/api/predictions/{RUN}/capsule").status_code == 401
    api = create_app(root=_scenes(base / "other"), token=None).openapi()
    content = api["paths"]["/api/predictions/{run_id}/capsule"]["get"]["responses"]["200"]
    assert content["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/RunCapsule"
    }


def test_a_file_of_exactly_the_limit_is_read(base: Path) -> None:
    text = card_text(capsule_of(RUN))
    padded = text + " " * (SERVE_LIMIT - len(text.encode("utf-8")))
    (base / "p" / RUN / "capsule.json").write_text(padded, encoding="utf-8")
    body = _get(_client(base), RUN).json()
    assert body["state"] == "present", body["problem"]
    assert body["size_bytes"] == SERVE_LIMIT


# --- missing ----------------------------------------------------------------------------


PROVENANCE: dict[str, object] = {"plugin": "synthetic-plugin", "model": "fusion-a"}


@pytest.mark.parametrize(
    ("provenance", "job_spec", "reason", "words"),
    [
        (PROVENANCE, True, "job_spec", "--capsule --root"),
        (PROVENANCE, False, "no_job_spec", "--allow-no-job-spec"),
        (None, False, "no_provenance", f"export {RUN} --root"),
        (None, True, "no_provenance", f"export {RUN} --root"),
    ],
    ids=["job-spec", "no-job-spec", "no-provenance", "no-provenance-with-spec"],
)
def test_a_run_without_a_capsule_says_so_with_the_command_the_exporter_accepts(
    tmp_path: Path,
    provenance: dict[str, object] | None,
    job_spec: bool,
    reason: MissingReason,
    words: str,
) -> None:
    """The exporter refuses a capsule of a run without provenance, and one without its job
    spec unless --allow-no-job-spec is given, so the command follows the run's run.json and
    whether its job spec is where planning writes it (looked up, never read)."""
    _write_run(tmp_path / "p", RUN, provenance)
    if job_spec:
        (tmp_path / "p" / ".slurm").mkdir()
        (tmp_path / "p" / ".slurm" / f"{RUN}.job.json").write_text("{}", encoding="utf-8")
    answer = _get(_client(tmp_path), RUN)
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert (body["state"], body["missing_reason"]) == ("missing", reason)
    assert body["capsule"] is None and body["problem"] is None
    assert body["command"] == make_command(RUN, reason)
    assert words in body["command"]
    capsule = "--capsule" in shlex.split(body["command"])
    assert capsule == (reason != "no_provenance")
    assert RunCapsule.model_validate(body).model_dump() == body


@pytest.mark.parametrize("reason", REASONS)
@pytest.mark.parametrize("run_id", AWKWARD_RUN_IDS)
def test_the_command_for_any_run_id_is_the_export_of_that_run(
    run_id: str, reason: MissingReason
) -> None:
    argv = shlex.split(make_command(run_id, reason))
    assert argv[:3] == ["coperceive", "repro", "export"]
    args = build_parser("repro").parse_args(argv[1:])
    assert args.repro_command == "export"
    assert args.run_id == run_id
    assert args.capsule is (reason != "no_provenance")
    assert args.allow_no_job_spec is (reason == "no_job_spec")
    assert (args.root, args.predictions) == ("SCENES", "PREDICTIONS")
    assert args.out == f"PREDICTIONS/{run_id}/capsule.json"


@pytest.mark.parametrize("reason", ["bundle", "no_provenance"])
@pytest.mark.parametrize("run_id", AWKWARD_RUN_IDS)
def test_the_bundle_command_for_any_run_id_exports_that_run(
    run_id: str, reason: MissingReason
) -> None:
    argv = shlex.split(make_command(run_id, reason, bundle=True))
    assert argv[:3] == ["coperceive", "bundle", "export"]
    args = build_parser("bundle").parse_args(argv[1:])
    assert args.bundle_command == "export"
    assert args.run_id == run_id
    assert args.capsule is (reason == "bundle")
    assert (args.root, args.predictions) == ("SCENES", "PREDICTIONS")
    assert args.out == "results.cpbundle"


# --- the command shown, run -------------------------------------------------------------


def _main_ok(argv: list[str]) -> None:
    try:
        main(argv)
    except SystemExit as exc:
        assert not exc.code, argv


@pytest.fixture(scope="module")
def model_run(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """``<tmp>/scenes``, ``<tmp>/predictions`` (with ``.slurm``) and a synthetic checkpoint:
    a run of the fake plugin planned with ``model run --slurm`` (nothing is submitted), then
    run and scored on this machine, as ``tests/test_repro_capsule_export.py`` makes one."""
    root = tmp_path_factory.mktemp("capsule-route-run")
    scenes = root / "scenes"
    write_scene(replace(cooperative_scene(), scene_id="coop"), scenes / "coop")
    weights = root / "weights" / "ck.zip"
    weights.parent.mkdir()
    weights.write_bytes(b"synthetic checkpoint bytes\n" * 64)
    common = [
        *("model", "run", "--manifest", str(CHECKPOINT_MANIFEST), "--scenes", str(scenes)),
        *("--out", str(root / "predictions"), "--run-id", MODEL_RUN),
        *("--option", f"checkpoint={weights}"),
    ]
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(socket, "gethostname", lambda: "node042.cluster.example")
        for name in ("SLURM_JOB_ID", "CUDA_VISIBLE_DEVICES"):
            patch.delenv(name, raising=False)
        _main_ok(
            [
                *common,
                *("--slurm", "--slurm-partition", "test-partition"),
                *("--slurm-python", "/opt/venv/bin/python"),
                *("--slurm-logs", str(root / "logs"), "--slurm-results", str(root / "results")),
                *("--slurm-scratch-template", "/scratch/$USER/$SLURM_JOB_ID"),
            ]
        )
        _main_ok([*common, "--evaluate"])
    return root


def _drop_job_spec(root: Path) -> None:
    (root / "predictions" / ".slurm" / f"{MODEL_RUN}.job.json").unlink()


def _drop_provenance(root: Path) -> None:
    path = root / "predictions" / MODEL_RUN / "run.json"
    meta = json.loads(path.read_text(encoding="utf-8"))
    del meta["provenance"]
    path.write_text(json.dumps(meta, indent=2), encoding="utf-8")


def _keep(_root: Path) -> None:
    return None


def _with_folders(command: str, root: Path) -> list[str]:
    """The words of ``command`` with this test's folders for SCENES and PREDICTIONS."""
    folders = {"SCENES": str(root / "scenes"), "PREDICTIONS": str(root / "predictions")}
    argv: list[str] = []
    for word in shlex.split(command):
        head, slash, rest = word.partition("/")
        argv.append(folders[head] + slash + rest if head in folders else word)
    return argv


@pytest.mark.parametrize(
    ("change", "reason", "version"),
    [
        (_keep, "job_spec", 2),
        (_drop_job_spec, "no_job_spec", 2),
        (_drop_provenance, "no_provenance", 1),
    ],
    ids=["job-spec", "no-job-spec", "no-provenance"],
)
def test_the_command_shown_writes_the_document_the_route_then_serves(
    model_run: Path, tmp_path: Path, change: Any, reason: str, version: int
) -> None:
    """For each kind of run the command shown, run with the real folders, is accepted by
    the exporter and writes capsule.json in the run folder, which the route then serves."""
    root = tmp_path / "copy"
    shutil.copytree(model_run, root)
    change(root)
    client = _test_client(
        create_app(root=root / "scenes", token=TOKEN, predictions=root / "predictions")
    )
    body = _get(client, MODEL_RUN).json()
    assert (body["state"], body["missing_reason"]) == ("missing", reason), body
    argv = _with_folders(body["command"], root)
    assert argv[0] == "coperceive"
    _main_ok(argv[1:])
    written = root / "predictions" / MODEL_RUN / "capsule.json"
    served = _get(client, MODEL_RUN).json()
    assert served["state"] == "present", served["problem"]
    assert (served["source"], served["schema_version"]) == ("run", version)
    assert served["capsule"] == json.loads(written.read_text(encoding="utf-8"))
    assert served["sha256"] == hashlib.sha256(written.read_bytes()).hexdigest()
    if version == 2:
        assert served["capsule"]["run"]["run_id"] == MODEL_RUN
        assert (served["capsule"]["job"] is None) == (reason == "no_job_spec")


def test_an_awkward_run_id_reaches_its_own_folder(tmp_path: Path) -> None:
    """A capsule's own run id is a plain name, but a run folder may have any name the
    predictions rule allows: the route finds that folder and quotes its id."""
    run_id = "it's $HOME `x` \u00e8"
    _write_run(tmp_path / "p", run_id)
    answer = _get(_client(tmp_path), run_id)
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert (body["run_id"], body["state"]) == (run_id, "missing")
    assert body["command"] == make_command(run_id, "no_provenance")
    assert shlex.split(body["command"])[3] == run_id


# --- refused ----------------------------------------------------------------------------


def _drop_results(document: dict[str, Any]) -> dict[str, Any]:
    del document["results"]
    return document


def _edit_a_count(document: dict[str, Any]) -> dict[str, Any]:
    document["run"]["counts"]["frames_run"] = 41
    return document


def _another_run(_document: dict[str, Any]) -> dict[str, Any]:
    return capsule_of("another-run")


@pytest.mark.parametrize(
    ("change", "said"),
    [
        (_drop_results, "fails its check: "),
        (_edit_a_count, "the file was changed after it was written"),
        (_another_run, "is the capsule of run another-run, not of run fusion-run"),
    ],
    ids=["schema", "edited", "other-run"],
)
def test_a_capsule_that_fails_its_check_is_refused_with_the_reason(
    base: Path, change: Any, said: str
) -> None:
    document = change(capsule_of(RUN))
    (base / "p" / RUN / "capsule.json").write_text(card_text(document), encoding="utf-8")
    answer = _get(_client(base), RUN)
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["state"] == "refused"
    assert body["capsule"] is None and body["sha256"] is None
    assert body["problem"].startswith("capsule.json in the run folder ")
    assert said in body["problem"]


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("{not json", "is not JSON text"),
        ('{"schema_version": NaN}', "is not JSON text (NaN is not a JSON number)"),
        ("[1, 2]", "is not a JSON object"),
        ("[" * 100_000 + "]" * 100_000, "is nested too deeply to be read as JSON"),
    ],
    ids=["broken", "nan", "list", "deep"],
)
def test_a_file_that_is_not_one_json_object_is_refused(base: Path, text: str, said: str) -> None:
    (base / "p" / RUN / "capsule.json").write_text(text, encoding="utf-8")
    body = _get(_client(base), RUN).json()
    assert body["state"] == "refused"
    assert said in body["problem"], body["problem"]
    assert "Export the capsule again" in body["problem"]


@pytest.mark.parametrize("depth", [MAX_DEPTH + 1, 1_200, 5_000])
@pytest.mark.parametrize("inside", [False, True], ids=["array", "in-an-object"])
def test_a_document_nested_too_deeply_is_refused_as_an_answer(
    base: Path, depth: int, inside: bool
) -> None:
    """Python 3.12 and later read JSON nested deeper than the interpreter's recursion
    limit; such a document is refused before the checks, which recurse, ever see it."""
    arrays = depth - 1 if inside else depth  # the object is one level
    nested = "[" * arrays + "]" * arrays
    text = '{"schema": "coperceive-repro-card", "x": ' + nested + "}" if inside else nested
    (base / "p" / RUN / "capsule.json").write_text(text, encoding="utf-8")
    answer = _get(_client(base), RUN)
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["state"] == "refused"
    problem = body["problem"]
    if inside:
        assert "is nested too deeply to be read as JSON" in problem, problem
    else:
        # A top-level array is not an object, whichever of the two is found first.
        assert "is not a JSON object" in problem or "nested too deeply" in problem, problem


def test_a_capsule_at_the_depth_bound_is_checked_as_usual(base: Path) -> None:
    document = capsule_of(RUN)
    value: list[Any] = []
    deepest = value
    for _ in range(MAX_DEPTH - 2):
        deepest.append([])
        deepest = deepest[0]
    document["padding"] = value
    (base / "p" / RUN / "capsule.json").write_text(card_text(document), encoding="utf-8")
    body = _get(_client(base), RUN).json()
    assert body["state"] == "refused"
    assert "fails its check: " in body["problem"], body["problem"]
    assert "nested too deeply" not in body["problem"]


@pytest.mark.parametrize(
    ("version", "said"),
    [
        (3, "is a repro card of version 3, written by a newer coperceive"),
        (99, "is a repro card of version 99, written by a newer coperceive"),
        (0, "has no repro card version the viewer reads"),
        ("2", "has no repro card version the viewer reads"),
        (True, "has no repro card version the viewer reads"),
        (None, "has no repro card version the viewer reads"),
    ],
    ids=["3", "99", "0", "text", "bool", "missing"],
)
def test_a_document_of_a_version_the_viewer_does_not_read_is_refused(
    base: Path, version: object, said: str
) -> None:
    """A repro card above version 2 passes the card check with its envelope only, so the
    route refuses every version but 1 and 2 before the check, and says what to do."""
    document: dict[str, Any] = {"schema": "coperceive-repro-card", "id": "card-0123456789ab"}
    if version is not None:
        document["schema_version"] = version
    (base / "p" / RUN / "capsule.json").write_text(json.dumps(document), encoding="utf-8")
    body = _get(_client(base), RUN).json()
    assert body["state"] == "refused"
    assert body["capsule"] is None
    assert body["problem"].startswith(f"capsule.json in the run folder {said}"), body["problem"]
    newer = isinstance(version, int) and not isinstance(version, bool) and version > 2
    assert body["problem"].endswith(
        "Update coperceive to view it." if newer else "Export the capsule again."
    )


def _version_1_card(base: Path, run_id: str) -> dict[str, Any]:
    """A version 1 card of ``run_id`` made by ``export_card`` from an evaluated run."""
    scenes = base / "work" / "scenes"
    scene = cooperative_scene()
    write_scene(scene, scenes / scene.scene_id)
    predictions = base / "work" / "predictions"
    _write_run(predictions, run_id)
    report = evaluate_run(
        scenes, predictions, run_id, DEFAULT_CONFIG, created_utc="2026-12-01T00:00:00Z"
    )
    assert report.evaluated == (scene.scene_id,), report
    card: dict[str, Any] = export_card(
        ExportRequest(
            run_id=run_id,
            scenes_root=scenes,
            predictions_root=predictions,
            created_utc="2026-12-01T00:00:00Z",
        )
    )
    assert card["schema_version"] == 1 and check_card(card) == []
    assert card["id"] == version_1_card_id(run_id, card["created_utc"], card["predictions_sha256"])
    return card


def test_a_version_1_card_of_the_run_in_its_folder_is_served(base: Path) -> None:
    card = _version_1_card(base, RUN)
    (base / "p" / RUN / "capsule.json").write_text(card_text(card), encoding="utf-8")
    body = _get(_client(base), RUN).json()
    assert (body["state"], body["source"], body["schema_version"]) == ("present", "run", 1)
    assert body["capsule"] == json.loads(card_text(card))


def test_a_version_1_card_of_another_run_is_refused(base: Path) -> None:
    """A version 1 card names no run, but its id is derived from the run id: the card of
    another run copied into this run's folder is refused."""
    card = _version_1_card(base, "another-run")
    (base / "p" / RUN / "capsule.json").write_text(card_text(card), encoding="utf-8")
    body = _get(_client(base), RUN).json()
    assert body["state"] == "refused"
    assert body["problem"] == (
        "capsule.json in the run folder is a version 1 repro card whose id is not that of run "
        f"{RUN}: it is the card of another run, or it was edited. Export the card of this run "
        "into its own folder."
    )


def test_a_file_that_is_not_utf8_is_refused(base: Path) -> None:
    (base / "p" / RUN / "capsule.json").write_bytes(b'{"a": "\xff"}')
    body = _get(_client(base), RUN).json()
    assert body["state"] == "refused"
    assert "is not JSON text" in body["problem"]


def test_a_file_over_the_limit_is_refused_without_being_read(base: Path) -> None:
    (base / "p" / RUN / "capsule.json").write_bytes(b" " * (SERVE_LIMIT + 1))
    body = _get(_client(base), RUN).json()
    assert body["state"] == "refused"
    assert f"has {SERVE_LIMIT + 1} bytes, more than the {SERVE_LIMIT}" in body["problem"]


def test_a_folder_named_like_the_capsule_is_refused(base: Path) -> None:
    (base / "p" / RUN / "capsule.json").mkdir()
    body = _get(_client(base), RUN).json()
    assert body["state"] == "refused"
    assert body["problem"] == "capsule.json in the run folder is not a file."


# --- links ------------------------------------------------------------------------------


@pytest.mark.parametrize("inside", [False, True], ids=["outside", "inside"])
def test_a_capsule_that_is_a_link_is_refused_and_its_target_never_served(
    base: Path, inside: bool
) -> None:
    target = (base / "p" / RUN / "real.json") if inside else (base / "elsewhere.json")
    target.write_text(card_text(capsule_of(RUN)), encoding="utf-8")
    (base / "p" / RUN / "capsule.json").symlink_to(target)
    body = _get(_client(base), RUN).json()
    assert body["state"] == "refused"
    assert body["capsule"] is None and body["sha256"] is None
    assert body["problem"].startswith("capsule.json in the run folder is a link.")


def test_a_run_folder_that_is_a_link_is_refused(tmp_path: Path) -> None:
    real = _write_run(tmp_path / "outside", RUN)
    (real / "capsule.json").write_text(card_text(capsule_of(RUN)), encoding="utf-8")
    (tmp_path / "p").mkdir()
    (tmp_path / "p" / RUN).symlink_to(real, target_is_directory=True)
    body = _get(_client(tmp_path), RUN).json()
    assert body["state"] == "refused"
    assert body["capsule"] is None
    assert body["problem"].startswith(f"The run folder {RUN} is a link.")


def test_a_file_swapped_for_a_link_after_it_was_looked_at_is_refused(base: Path) -> None:
    """The file is opened without following a link and must be the one that was looked
    at: a swap between the two is refused (here the swap is made by hand in between)."""
    path = base / "p" / RUN / "capsule.json"
    path.write_text(card_text(capsule_of(RUN)), encoding="utf-8")
    seen = path.lstat()
    other = base / "other.json"
    other.write_text(card_text(capsule_of(RUN)), encoding="utf-8")
    path.unlink()
    path.symlink_to(other)
    read = capsule_bytes(path, seen)
    assert isinstance(read, str)
    if hasattr(os, "O_NOFOLLOW"):
        assert read.startswith("cannot be read")


def test_a_file_swapped_for_a_fifo_is_refused_without_waiting_for_a_writer(base: Path) -> None:
    """Opened without blocking: a FIFO in place of the file looked at is refused at once,
    as another file, and a FIFO is refused as not a regular file even when it is the one
    that was looked at. No one ever writes to the FIFO."""
    path = base / "p" / RUN / "capsule.json"
    path.write_text(card_text(capsule_of(RUN)), encoding="utf-8")
    seen = path.lstat()
    path.unlink()
    os.mkfifo(path)
    assert capsule_bytes(path, seen) == "changed while it was read. Open the capsule again."
    assert capsule_bytes(path, path.lstat()) == (
        "changed while it was read. Open the capsule again."
    )
    body = _get(_client(base), RUN).json()
    assert (body["state"], body["problem"]) == (
        "refused",
        "capsule.json in the run folder is not a file.",
    )


# --- the request ------------------------------------------------------------------------


def test_a_bad_run_id_is_400_and_an_unknown_run_404(base: Path) -> None:
    client = _client(base)
    assert _get(client, ".hidden").status_code == 400
    answer = _get(client, "no-such-run")
    assert answer.status_code == 404
    assert answer.json()["detail"] == "no run 'no-such-run' under the predictions root"


def test_a_server_without_predictions_says_so(tmp_path: Path) -> None:
    client = _test_client(create_app(root=_scenes(tmp_path), token=None))
    answer = client.get(f"/api/predictions/{RUN}/capsule")
    assert answer.status_code == 404
    assert answer.json()["detail"] == "no predictions root"


# --- an opened bundle -------------------------------------------------------------------


def _opened_bundle(
    base: Path, card: dict[str, Any] | None, provenance: dict[str, object] | None = None
) -> Path:
    """The folder layout ``coperceive bundle open`` extracts, written by hand."""
    folder = base / "opened"
    _write_run(folder / "predictions", RUN, provenance)
    _scenes(folder)
    if card is not None:
        (folder / "repro").mkdir()
        (folder / "repro" / "card.json").write_text(card_text(card), encoding="utf-8")
    report = {"schema": "coperceive-bundle-open", "schema_version": 1, "run_id": RUN}
    (folder / "open.json").write_text(json.dumps(report), encoding="utf-8")
    return folder


@pytest.fixture
def bundle_client(tmp_path: Path) -> Iterator[tuple[Path, Any]]:
    folder = _opened_bundle(tmp_path, capsule_of(RUN))
    app = create_app(
        root=folder / "scenes",
        token=None,
        predictions=folder / "predictions",
        bundle_info=folder / "open.json",
    )
    with _test_client(app) as client:
        yield folder, client


def test_the_run_of_an_opened_bundle_shows_the_bundles_capsule(
    bundle_client: tuple[Path, Any],
) -> None:
    folder, client = bundle_client
    answer = client.get(f"/api/predictions/{RUN}/capsule")
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["state"] == "present"
    assert body["source"] == "bundle"
    data = (folder / "repro" / "card.json").read_bytes()
    assert body["capsule"] == json.loads(data)
    assert body["sha256"] == hashlib.sha256(data).hexdigest()


def test_a_bundle_whose_repro_folder_is_a_link_is_refused(tmp_path: Path) -> None:
    folder = _opened_bundle(tmp_path, None)
    real = tmp_path / "real-repro"
    real.mkdir()
    (real / "card.json").write_text(card_text(capsule_of(RUN)), encoding="utf-8")
    (folder / "repro").symlink_to(real, target_is_directory=True)
    body = read_run_capsule(
        folder / "predictions", RUN, bundle_card(folder / "open.json", {"run_id": RUN})
    )
    assert body["state"] == "refused"
    assert body["problem"] == (
        "repro in the bundle is a link, and the viewer does not follow a link to a capsule."
    )


@pytest.mark.parametrize(
    ("provenance", "reason"),
    [(PROVENANCE, "bundle"), (None, "no_provenance")],
    ids=["model-run", "no-provenance"],
)
def test_a_bundle_without_a_card_names_the_bundle_export(
    tmp_path: Path, provenance: dict[str, object] | None, reason: MissingReason
) -> None:
    folder = _opened_bundle(tmp_path, None, provenance)
    body = read_run_capsule(
        folder / "predictions", RUN, bundle_card(folder / "open.json", {"run_id": RUN})
    )
    assert (body["state"], body["source"], body["missing_reason"]) == (
        "missing",
        "bundle",
        reason,
    )
    assert body["command"] == make_command(RUN, reason, bundle=True)


def test_a_bundle_with_a_version_1_card_shows_that_card(tmp_path: Path) -> None:
    """A bundle exported without ``--capsule`` carries a version 1 card: it is shown as
    the run's card, checked like a capsule."""
    card = _version_1_card(tmp_path, RUN)
    folder = _opened_bundle(tmp_path, card)
    body = read_run_capsule(
        folder / "predictions", RUN, bundle_card(folder / "open.json", {"run_id": RUN})
    )
    assert body["state"] == "present", body["problem"]
    assert body["schema_version"] == 1
    assert body["capsule"] == json.loads(card_text(card))


def test_another_run_beside_a_bundle_is_read_from_its_own_folder(
    bundle_client: tuple[Path, Any],
) -> None:
    folder, client = bundle_client
    _write_run(folder / "predictions", "second-run")
    body = client.get("/api/predictions/second-run/capsule").json()
    assert body["state"] == "missing"
    assert body["source"] == "run"
