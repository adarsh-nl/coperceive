# SPDX-License-Identifier: Apache-2.0
# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportPrivateUsage=false
"""``repro export --capsule``: fingerprints of a finished run, the capsule, its check, the
scrubber rule for paths inside a value, the capsule inside a bundle, and the summary check.

The run is made here with the fake plugin on a synthetic scene: it is planned with
``model run --slurm`` (nothing is submitted, no test calls ``sbatch``), then run and scored
on this machine. The checkpoint is a few synthetic bytes. No value comes from a real run.
"""

from __future__ import annotations

import getpass
import hashlib
import json
import re
import shutil
import socket
import zipfile
from collections.abc import Iterator, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pyarrow.parquet as pq
import pytest
from coperceive.bundle import BundleExportRequest, export_bundle, open_bundle
from coperceive.bundle.export import BundleExportError
from coperceive.cli import main
from coperceive.evaluation.config import threshold_key
from coperceive.evaluation.report import aggregate, ap_column, collect, pooled_ap
from coperceive.repro.capsule import card_id, experiment_id
from coperceive.repro.capsule_export import (
    CapsuleRequest,
    box_digests,
    digest_file,
    export_capsule,
)
from coperceive.repro.export import check_card
from coperceive.repro.schema import ReproError, validate_card
from coperceive.repro.scrub import leaks, scrub_card, scrub_text
from coperceive.repro.summary import AP_TOLERANCE, build_summary
from coperceive.store import write_scene

from tests.cooperative import cooperative_scene
from tests.fake_model_plugin import MANIFEST as FAKE
from tests.test_repro_capsule import _schema_problems

CHECKPOINT_MANIFEST = FAKE.with_name("model-checkpoint.yaml")
RUN = "r1"
Capsule = dict[str, Any]


@pytest.fixture(autouse=True)
def fixed_runtime_markers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the account, host and home the scrubber and the leak scan read from this machine."""
    monkeypatch.setattr(getpass, "getuser", lambda: "zz9999")
    monkeypatch.setattr(socket, "gethostname", lambda: "node042.cluster.example")
    monkeypatch.setattr(socket, "getfqdn", lambda: "node042.cluster.example")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: Path("/home/zz9999")))
    monkeypatch.setenv("USER", "zz9999")
    monkeypatch.setenv("LOGNAME", "zz9999")


# -- the scrubber: a path inside a value ---------------------------------------------------------

PATHS_INSIDE = [
    "checkpoint=/home/otheruser/weights/model.pth",
    "ckpt_root=/data/lab/ckpts",
    "ckpt=~/weights/a.pth",
    "ckpt=~otheruser/weights/a.pth",
    'note="/srv/lab/run 3"',
    "note='/srv/lab'",
    "a=/x/one,b=/y/two",
    "checkpoint: /data/lab/a.pth",
    "checkpoint:/data/lab/a.pth",
    "url=file:///srv/lab/a.pth",
    "weights=C:\\models\\a.pth",
    "weights=D:/models/a.pth",
    "share=\\\\fileserver\\lab\\a.pth",
    "(/data/lab/a.pth)",
    "[/data/lab/a.pth]",
    "{/data/lab/a.pth}",
    # Dropped on purpose: a `/` after white space starts a path, as in `--ckpt /data/x`.
    "IoU 0.5 /0.7",
    "url=https://example.test/x,root=/data/lab",
]
ONLY_LOOKS_LIKE_A_PATH = [
    "km/h",
    "1/2",
    "and/or",
    "a / b",
    "AP 0.5/0.7",
    "N/A",
    "v1.2/x",
    "data_/x",
    "+/-",
    "python/3.11.9",
    "<path>/model.pth",
    "fake/default",
    "approx ~2 GB",
    "(a+b)/2",
    "50%/50%",
    "x*/y",
    "#/x",
    "?/x",
    "a;/b",
    "pattern=\\\\d+",
    # What the card scrubber and the bundle scrubber wrote for a URL before.
    "[redacted]/org/x",
    "https://[redacted]/o/r.git",
    "https://[redacted]<path>/r.git",
]


@pytest.mark.parametrize("value", PATHS_INSIDE)
def test_a_path_inside_a_value_is_a_leak_and_is_scrubbed(value: str) -> None:
    assert leaks({"note": value}) == ["$.note contains a filesystem path"]
    cleaned = scrub_card({"pipeline": {"value": value}, "unknown": []})
    assert cleaned["pipeline"] == {"value": None}
    assert cleaned["unknown"] == ["pipeline.value"]


def test_a_list_of_such_values_is_scrubbed_item_by_item() -> None:
    values = ["a=/x/one", "b=~/y", "plain", "c=1/2"]
    assert leaks({"options": values}) == [
        "$.options[0] contains a filesystem path",
        "$.options[1] contains a filesystem path",
    ]
    cleaned = scrub_card({"options": values, "unknown": []})
    assert cleaned["options"] == [None, None, "plain", "c=1/2"]
    assert cleaned["unknown"] == ["options[0]", "options[1]"]


@pytest.mark.parametrize("value", ONLY_LOOKS_LIKE_A_PATH)
def test_a_value_that_only_looks_like_a_path_is_kept(value: str) -> None:
    assert leaks({"note": value}) == []
    assert scrub_card({"note": value, "unknown": []}) == {"note": value, "unknown": []}


HOST_BEFORE_A_PATH = [
    ("see example.org/docs", "see [redacted]/docs"),
    ("repo=github.com/org/x", "repo=[redacted]/org/x"),
    ("repo=https://github.com/o/r.git", "repo=https://[redacted]/o/r.git"),
]


@pytest.mark.parametrize(("value", "kept"), HOST_BEFORE_A_PATH)
def test_a_redacted_host_before_a_path_is_kept_and_passes_the_scan(value: str, kept: str) -> None:
    """The scrubber's own output is never a leak: `[redacted]/org/x` is not a path, and a URL
    other than `file://` keeps its path with the host redacted, as before."""
    cleaned = scrub_card({"v": value, "unknown": []})
    assert cleaned == {"v": kept, "unknown": ["v"]}
    assert leaks(cleaned) == []


# The documented limit of the rule: a URL other than `file://` runs to white space, a quote or
# a comma, and no path is looked for inside it, in its parameters or its query.
PATHS_INSIDE_A_URL = [
    "url=https://localhost/x;root=/data/lab",
    "url=https://localhost/x?root=/data/lab",
    "url=https://localhost/x?a=1&root=/data/lab",
]


@pytest.mark.parametrize("value", PATHS_INSIDE_A_URL)
def test_a_path_inside_a_url_is_kept_by_the_card_rule_and_rewritten_in_a_bundle(
    value: str,
) -> None:
    assert leaks({"note": value}) == []
    assert scrub_card({"note": value, "unknown": []}) == {"note": value, "unknown": []}
    # The bundle exporter's text rules do find it, so a bundle never carries it.
    assert scrub_text(value) == value.replace("/data/lab", "<path>")


@pytest.mark.parametrize(
    "value",
    [
        *PATHS_INSIDE,
        *ONLY_LOOKS_LIKE_A_PATH,
        *(value for value, _ in HOST_BEFORE_A_PATH),
        *PATHS_INSIDE_A_URL,
    ],
)
def test_what_the_card_scrubber_writes_always_passes_the_leak_scan(value: str) -> None:
    more = ["run on node042.cluster.example", "zz9999@login.example.edu", "/home/zz9999/x"]
    card = scrub_card({"v": value, "options": [value, *more], "unknown": []})
    assert leaks(card) == []


def test_a_version_1_card_drops_an_option_that_holds_a_path_of_another_account() -> None:
    """The case the exporting machine's own markers cannot catch: the path names an account
    and a folder that this machine does not have."""
    card = scrub_card(
        {"pipeline": {"arguments": [{"name": "option", "value": "checkpoint=/home/u1/w.pth"}]}}
    )
    assert card["pipeline"] == {"arguments": [{"name": "option", "value": None}]}
    assert "pipeline.arguments[0].value" in cast(list[str], card["unknown"])
    assert leaks(card) == []


# -- a finished run: planned, run, scored --------------------------------------------------------


@pytest.fixture(scope="module")
def finished_run(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """``<tmp>/scenes``, ``<tmp>/predictions`` (with ``.slurm``) and ``<tmp>/weights/ck.zip``."""
    root = tmp_path_factory.mktemp("capsule-run")
    scenes = root / "scenes"
    write_scene(replace(cooperative_scene(), scene_id="coop"), scenes / "coop")
    weights = root / "weights" / "ck.zip"
    weights.parent.mkdir()
    weights.write_bytes(b"synthetic checkpoint bytes\n" * 64)
    common = [
        *("model", "run", "--manifest", str(CHECKPOINT_MANIFEST), "--scenes", str(scenes)),
        *("--out", str(root / "predictions"), "--run-id", RUN),
        *("--option", f"checkpoint={weights}"),
    ]
    with pytest.MonkeyPatch.context() as patch:
        # The run records the host and, in a scheduler's job, the job id and the GPU.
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


def _main_ok(argv: list[str]) -> None:
    try:
        main(argv)
    except SystemExit as exc:
        assert not exc.code, argv


@pytest.fixture
def run_copy(finished_run: Path, tmp_path: Path) -> Iterator[Path]:
    """A copy of the finished run that a test may change."""
    target = tmp_path / "copy"
    shutil.copytree(finished_run, target)
    yield target


def _export(root: Path, **changes: object) -> Capsule:
    request = CapsuleRequest(
        run_id=RUN, scenes_root=root / "scenes", predictions_root=root / "predictions"
    )
    return export_capsule(replace(request, **changes))


def _cli(root: Path, out: Path, *more: str) -> None:
    main(
        [
            *("repro", "export", RUN, "--capsule", "--root", str(root / "scenes")),
            *("--predictions", str(root / "predictions"), "--out", str(out), *more),
        ]
    )


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_a_capsule_of_a_finished_run_passes_its_check_and_holds_no_path(
    finished_run: Path, tmp_path: Path
) -> None:
    out = tmp_path / "capsule.json"
    _cli(finished_run, out)
    capsule: Capsule = json.loads(out.read_text(encoding="utf-8"))
    assert capsule["schema_version"] == 2
    assert validate_card(capsule) == []
    assert _schema_problems(capsule) == []
    assert check_card(capsule) == []
    assert leaks(capsule) == []
    text = out.read_text(encoding="utf-8")
    for forbidden in (str(finished_run), "zz9999", "node042", "/scratch", "/opt/venv"):
        assert forbidden not in text
    assert capsule["id"] == card_id(capsule)
    assert capsule["experiment"]["id"] == experiment_id(capsule["experiment"])
    assert capsule["job"]["run_id"] == capsule["run"]["run_id"] == RUN
    assert capsule["run"]["status"] == "complete"
    assert capsule["run"]["scheduler"] == {"kind": "local", "job_id": None, "array_task_id": None}
    assert "by_scene" not in capsule["metrics"]
    assert capsule["results"]["summary"]["scenes_evaluated"] == 1


def test_the_fingerprints_are_the_sha256_of_the_files_the_run_wrote_and_read(
    finished_run: Path,
) -> None:
    capsule = _export(finished_run)
    predictions = finished_run / "predictions"
    boxes = predictions / RUN / "coop" / "boxes.parquet"
    assert capsule["run"]["outputs"]["boxes"] == [
        {"scene_id": "coop", "sha256": _sha256(boxes), "rows": pq.read_table(boxes).num_rows}
    ]
    listing = _sha256(predictions / ".slurm" / f"{RUN}.scenes.txt")
    assert capsule["experiment"]["split"]["listing_sha256"] == listing
    weights = (finished_run / "weights" / "ck.zip").read_bytes()
    expected = {
        "file_name": "ck.zip",
        "sha256": hashlib.sha256(weights).hexdigest(),
        "md5": hashlib.md5(weights, usedforsecurity=False).hexdigest(),
        "size_bytes": len(weights),
    }
    assert capsule["experiment"]["checkpoint"] == capsule["checkpoint"] == expected
    run_json = json.loads((predictions / RUN / "run.json").read_text(encoding="utf-8"))
    assert run_json["provenance"]["checkpoint"]["md5"] == expected["md5"]
    bindings = {item["name"]: item for item in capsule["job"]["bindings"]}
    assert bindings["scenes"]["sha256"] == listing
    assert bindings["option-checkpoint"]["sha256"] == expected["sha256"]
    planned = json.loads((predictions / ".slurm" / f"{RUN}.job.json").read_text(encoding="utf-8"))
    planned_bindings = {item["name"]: item for item in planned["bindings"]}
    assert planned_bindings["scenes"]["sha256"] is None  # planning hashes no large input
    assert {**capsule["job"], "bindings": planned["bindings"]} == planned


def test_the_run_block_holds_only_the_fields_the_format_names(finished_run: Path) -> None:
    capsule = _export(finished_run)
    provenance = json.loads(
        (finished_run / "predictions" / RUN / "run.json").read_text(encoding="utf-8")
    )["provenance"]
    run = capsule["run"]
    assert set(run) == {
        *("run_id", "status", "started_utc", "ended_utc", "scheduler", "hardware", "code"),
        *("counts", "timings", "outputs", "eval_noise", "trained_with_noise", "loaded_model"),
    }
    assert run["counts"] == {
        "scenes": len(provenance["completed_scenes"]),
        "frames_run": provenance["frames_run"],
        "cache_hits": provenance["cache_hits"],
        "boxes_written": provenance["boxes_written"],
    }
    names = {"staging_s", "conversion_s", "inference_s", "per_sample_s", "wall_s"}
    assert set(run["timings"]) == names
    assert provenance["host"] == "node042.cluster.example"
    assert "node042" not in json.dumps(capsule)


def test_the_run_block_records_the_model_the_plugin_says_it_loaded(run_copy: Path) -> None:
    """``provenance.loaded_model`` when the plugin reported one that fits a label; ``null``
    and listed in ``unknown`` when it reported none (as the fake plugin of the run does)."""
    capsule = _export(run_copy)
    assert capsule["run"]["loaded_model"] is None
    assert "run.loaded_model" in capsule["unknown"]
    _provenance_field("loaded_model", "fusion_a_net")(run_copy)
    capsule = _export(run_copy)
    assert capsule["run"]["loaded_model"] == "fusion_a_net"
    assert "run.loaded_model" not in capsule["unknown"]
    assert validate_card(capsule) == [] and check_card(capsule) == []
    _provenance_field("loaded_model", 7)(run_copy)
    capsule = _export(run_copy)
    assert capsule["run"]["loaded_model"] is None
    assert "run.loaded_model" in capsule["unknown"]


def test_the_run_block_records_the_coperceive_commit_the_run_recorded(run_copy: Path) -> None:
    """The commit leaves ``unknown`` only when the run says it; a run of a coperceive that did
    not record it gives the block it always gave."""
    path = run_copy / "predictions" / RUN / "run.json"
    commit, changed = "run.code.coperceive_commit", "run.code.coperceive_changed"

    def exported(**recorded: object) -> tuple[Capsule, set[str]]:
        run = json.loads(path.read_text(encoding="utf-8"))
        for key in ("coperceive_commit", "coperceive_changed"):
            run["provenance"].pop(key, None)
        run["provenance"].update(recorded, git_commit=None)
        path.write_text(json.dumps(run), encoding="utf-8")
        capsule = _export(run_copy)
        assert validate_card(capsule) == [] and check_card(capsule) == []
        return capsule["run"]["code"], {commit, changed} & set(capsule["unknown"])

    plain = {"coperceive_commit": None, "plugin_commit": None}
    assert exported() == (plain, {commit})
    assert exported(coperceive_commit=None, coperceive_changed=None) == (plain, {commit})
    assert exported(coperceive_commit="/srv/lab", coperceive_changed=True) == (plain, {commit})
    known = {**plain, "coperceive_commit": "c3" * 20}
    assert exported(coperceive_commit="c3" * 20, coperceive_changed=None) == (known, {changed})
    for value in (True, False):
        code = {**known, "coperceive_changed": value}
        assert exported(coperceive_commit="c3" * 20, coperceive_changed=value) == (code, set())


def test_the_capsule_is_the_same_file_when_exported_twice(
    finished_run: Path, tmp_path: Path
) -> None:
    first, second = tmp_path / "one.json", tmp_path / "two.json"
    _cli(finished_run, first)
    _cli(finished_run, second)
    assert first.read_bytes() == second.read_bytes()
    capsule = json.loads(first.read_text(encoding="utf-8"))
    run_dir = finished_run / "predictions" / RUN
    run_json = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    metrics = json.loads((run_dir / "coop" / "metrics.json").read_text(encoding="utf-8"))
    times = [run_json["created_utc"], run_json["provenance"]["ended_utc"], metrics["created_utc"]]
    assert capsule["created_utc"] == max(times)  # the newest input, never the wall clock


def test_the_summary_is_what_eval_report_pools(finished_run: Path) -> None:
    predictions = finished_run / "predictions"
    summary = cast(Capsule, build_summary(predictions, RUN))
    rows = collect(finished_run / "scenes", predictions, RUN)
    thresholds = cast(Sequence[float], rows[0].values["thresholds"])
    pooled_row = summary["rows"][-1]
    assert (pooled_row["agent_id"], pooled_row["source"]) == (None, None)
    totals = aggregate(rows, thresholds)
    per_class = pooled_ap(rows, thresholds)
    for score, threshold in zip(pooled_row["scores"], thresholds, strict=True):
        assert score["threshold"] == threshold
        assert score["map_all"] == totals[ap_column(threshold)]
        assert {item["category"]: item["ap"] for item in score["classes"]} == per_class[
            threshold_key(threshold)
        ]
    assert {name: pooled_row[name] for name in ("gt", "tp", "fp", "miss")} == {
        name: totals[name] for name in ("gt", "tp", "fp", "miss")
    }


def test_repro_check_compares_the_summary_with_the_scores_built_again(
    finished_run: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "capsule.json"
    _cli(finished_run, out)
    predictions = finished_run / "predictions"
    main(["repro", "check", str(out), "--predictions", str(predictions), "--run-id", RUN])
    assert capsys.readouterr().out.strip().endswith(f"checked {out}")
    capsule = json.loads(out.read_text(encoding="utf-8"))
    score = _first_ap(capsule)
    exact = score["ap"]
    score["ap"] = _nudged(exact, AP_TOLERANCE / 10)  # within the stated tolerance
    assert check_card(_restamp(capsule), predictions=predictions, run_id=RUN) == []
    score["ap"] = _nudged(exact, 0.01)
    (problem,) = check_card(_restamp(capsule), predictions=predictions, run_id=RUN)
    assert "AP of" in problem and "export the capsule again" in problem
    edited = json.loads(out.read_text(encoding="utf-8"))
    pooled = edited["results"]["summary"]["rows"][-1]
    pooled["precision"] = _nudged(pooled["precision"], 0.01)
    (problem,) = check_card(_restamp(edited), predictions=predictions, run_id=RUN)
    assert "precision of all outputs" in problem


def test_an_edited_capsule_is_refused(finished_run: Path, tmp_path: Path) -> None:
    out = tmp_path / "capsule.json"
    _cli(finished_run, out)
    edited = json.loads(out.read_text(encoding="utf-8"))
    edited["run"]["counts"]["cache_hits"] = 7
    out.write_text(json.dumps(edited), encoding="utf-8")
    with pytest.raises(SystemExit) as caught:
        main(["repro", "check", str(out)])
    assert caught.value.code == 1


def _nudged(value: float, by: float) -> float:
    """``value`` moved by ``by``, staying a ratio between 0 and 1."""
    return value - by if value >= by else value + by


def _first_ap(capsule: Capsule) -> dict[str, Any]:
    for row in capsule["results"]["summary"]["rows"]:
        for score in row["scores"]:
            for item in score["classes"]:
                if item["ap"] is not None:
                    return item
    raise AssertionError("the synthetic run scores no class")


def _restamp(document: Capsule) -> Capsule:
    document["experiment"]["id"] = experiment_id(document["experiment"])
    document["id"] = card_id(document)
    return document


# -- the summary check: rows it does not know, and rows given twice ------------------------------


def test_a_summary_row_for_an_output_the_run_does_not_score_is_named_as_such(
    finished_run: Path,
) -> None:
    capsule = _export(finished_run)
    capsule["results"]["summary"]["rows"][0]["agent_id"] = "nobody"
    predictions = finished_run / "predictions"
    (problem,) = check_card(_restamp(capsule), predictions=predictions, run_id=RUN)
    assert "has counts for nobody" in problem and "do not score" in problem
    assert "differs" not in problem


def test_a_summary_that_lists_a_row_twice_is_refused(finished_run: Path) -> None:
    capsule = _export(finished_run)
    rows = capsule["results"]["summary"]["rows"]
    rows.insert(0, json.loads(json.dumps(rows[0])))
    predictions = finished_run / "predictions"
    (problem,) = check_card(_restamp(capsule), predictions=predictions, run_id=RUN)
    assert "more than once" in problem


# -- refusals: nothing is written ----------------------------------------------------------------


def _refused(root: Path, tmp_path: Path, *more: str) -> None:
    out = tmp_path / "refused.json"
    with pytest.raises(SystemExit) as caught:
        _cli(root, out, *more)
    assert caught.value.code == 1
    assert not out.exists()


def test_a_run_without_a_job_spec_is_refused_with_what_to_do(
    run_copy: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (run_copy / "predictions" / ".slurm" / f"{RUN}.job.json").unlink()
    _refused(run_copy, tmp_path)
    err = capsys.readouterr().err
    assert f"No job spec for run {RUN}" in err
    assert "--job-spec" in err and "leave out --capsule" in err


def test_a_job_spec_elsewhere_is_named_with_job_spec(run_copy: Path, finished_run: Path) -> None:
    folder = run_copy / "elsewhere"
    shutil.move(run_copy / "predictions" / ".slurm", folder)
    with pytest.raises(ReproError, match="No job spec"):
        _export(run_copy)
    assert _export(run_copy, job_spec=folder / f"{RUN}.job.json") == _export(finished_run)


def test_a_missing_scenes_listing_is_refused(run_copy: Path) -> None:
    (run_copy / "predictions" / ".slurm" / f"{RUN}.scenes.txt").unlink()
    with pytest.raises(ReproError, match="listing of the files the job staged is not at"):
        _export(run_copy)


def test_a_checkpoint_that_is_gone_needs_a_copy_with_the_same_md5(
    run_copy: Path, finished_run: Path, tmp_path: Path
) -> None:
    """A job on a cluster loads its checkpoint from its scratch folder, which is gone after
    the job: the path run.json records is then not there."""
    path = run_copy / "predictions" / RUN / "run.json"
    run = json.loads(path.read_text(encoding="utf-8"))
    recorded = run["provenance"]["checkpoint"]
    original = Path(recorded["path"])
    recorded["path"] = str(tmp_path / "scratch-gone" / original.name)
    path.write_text(json.dumps(run), encoding="utf-8")
    with pytest.raises(ReproError, match="Pass --checkpoint") as caught:
        _export(run_copy)
    assert recorded["md5"] in str(caught.value)
    copy = tmp_path / "copy-of-ck.zip"
    shutil.copyfile(original, copy)
    assert _export(run_copy, checkpoint=copy) == _export(finished_run)
    other = tmp_path / "other.zip"
    other.write_bytes(b"other bytes")
    with pytest.raises(ReproError, match="not the file the run loaded"):
        _export(run_copy, checkpoint=other)


def test_a_job_spec_with_a_path_inside_an_option_value_is_refused(run_copy: Path) -> None:
    path = run_copy / "predictions" / ".slurm" / f"{RUN}.job.json"
    job = json.loads(path.read_text(encoding="utf-8"))
    job["options"].append({"name": "extra", "value": "root=/data/lab/x"})
    path.write_text(json.dumps(job), encoding="utf-8")
    with pytest.raises(ReproError, match=r"job spec at .* cannot be used .*options\[1\]\.value"):
        _export(run_copy)


def test_a_job_spec_of_another_model_is_refused(run_copy: Path) -> None:
    path = run_copy / "predictions" / ".slurm" / f"{RUN}.job.json"
    job = json.loads(path.read_text(encoding="utf-8"))
    job["model"] = "another"
    path.write_text(json.dumps(job), encoding="utf-8")
    with pytest.raises(ReproError, match="plans model another, but run r1 ran default"):
        _export(run_copy)


def test_a_value_the_leak_scan_refuses_stops_the_export_and_names_the_field(
    run_copy: Path,
) -> None:
    path = run_copy / "predictions" / RUN / "run.json"
    run = json.loads(path.read_text(encoding="utf-8"))
    run["provenance"]["gpu"] = "GPU on node042.cluster.example"
    path.write_text(json.dumps(run), encoding="utf-8")
    with pytest.raises(ReproError, match=r"capsule was not written: \$\.run\.hardware\.gpu"):
        _export(run_copy)


def test_a_fault_spec_with_a_path_inside_a_value_is_refused_not_scrubbed(run_copy: Path) -> None:
    path = run_copy / "predictions" / RUN / "run.json"
    run = json.loads(path.read_text(encoding="utf-8"))
    run["provenance"]["perturbation"] = {"seed": 1, "note": "from=/data/lab/faults"}
    path.write_text(json.dumps(run), encoding="utf-8")
    with pytest.raises(ReproError, match="contains a filesystem path"):
        _export(run_copy)


def _refusal(argv: list[str], capsys: pytest.CaptureFixture[str]) -> str:
    with pytest.raises(SystemExit) as caught:
        main(argv)
    assert caught.value.code == 1
    return capsys.readouterr().err


def test_capsule_options_need_a_local_run(
    finished_run: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "c.json"
    export = ["repro", "export", RUN, "--out", str(out)]
    err = _refusal([*export, "--job-spec", "x.json"], capsys)
    assert "--job-spec and --checkpoint are used with --capsule" in err
    err = _refusal([*export, "--capsule"], capsys)
    assert "--capsule reads a finished run on this machine: pass --root" in err
    assert "instead of --profile" in err
    with pytest.raises(SystemExit) as caught:
        _cli(finished_run, out, "--time-limit", "01:00:00")
    assert caught.value.code == 1
    err = capsys.readouterr().err
    assert "takes the scheduler request from the job spec" in err
    assert "leave out --time-limit" in err
    assert not out.exists()


def test_the_markdown_of_a_capsule_counts_the_scored_scenes(
    finished_run: Path, tmp_path: Path
) -> None:
    """A capsule with a summary leaves ``metrics.by_scene`` out; the companion still says how
    many scenes were scored."""
    out, notes = tmp_path / "capsule.json", tmp_path / "capsule.md"
    _cli(finished_run, out, "--markdown", str(notes))
    text = notes.read_text(encoding="utf-8")
    assert "Authoritative scores from coperceive eval run, 1 scene." in text


def test_a_scored_scene_without_outputs_is_counted_alike_at_export_and_at_check(
    run_copy: Path,
) -> None:
    """``scenes_evaluated`` counts the scored scenes (each folder with a ``metrics.json``) at
    export and at check, a scene that scores no output included."""
    run_dir = run_copy / "predictions" / RUN
    metrics = json.loads((run_dir / "coop" / "metrics.json").read_text(encoding="utf-8"))
    quiet = run_dir / "quiet"
    quiet.mkdir()
    shutil.copyfile(run_dir / "coop" / "matches.parquet", quiet / "matches.parquet")
    (quiet / "metrics.json").write_text(
        json.dumps({**metrics, "scene_id": "quiet", "outputs": []}), encoding="utf-8"
    )
    capsule = _export(run_copy)
    assert capsule["results"]["summary"]["scenes_evaluated"] == 2
    assert [item["scene_id"] for item in capsule["run"]["outputs"]["boxes"]] == ["coop"]
    assert check_card(capsule, predictions=run_copy / "predictions", run_id=RUN) == []


def _set_perturbation(root: Path, fault: dict[str, object]) -> None:
    path = root / "predictions" / RUN / "run.json"
    run = json.loads(path.read_text(encoding="utf-8"))
    run["provenance"]["perturbation"] = fault
    path.write_text(json.dumps(run), encoding="utf-8")


def _version_1(root: Path, tmp_path: Path) -> Capsule:
    out = tmp_path / "card.json"
    main(
        [
            *("repro", "export", RUN, "--root", str(root / "scenes")),
            *("--predictions", str(root / "predictions"), "--out", str(out)),
        ]
    )
    card: Capsule = json.loads(out.read_text(encoding="utf-8"))
    assert card["schema_version"] == 1
    assert check_card(card) == []
    return card


def test_a_version_1_export_keeps_a_redacted_host_before_a_path(
    run_copy: Path, tmp_path: Path
) -> None:
    """The export runs the leak scan on its own output: a host it redacted in front of a
    path (`repo=[redacted]/o/r`) must not make it refuse."""
    _set_perturbation(run_copy, {"seed": 1, "note": "repo=example.org/o/r"})
    card = _version_1(run_copy, tmp_path)
    assert card["perturbation"] == {"seed": 1, "note": "repo=[redacted]/o/r"}
    assert "perturbation.note" in card["unknown"]


def test_a_version_1_export_now_drops_a_path_inside_a_value(run_copy: Path, tmp_path: Path) -> None:
    """The change to version 1 output. Before: the card kept `"note": "from=/data/lab/faults"`
    as written. Now: `"note": null`, with `perturbation.note` listed in `unknown`."""
    _set_perturbation(run_copy, {"seed": 1, "note": "from=/data/lab/faults"})
    card = _version_1(run_copy, tmp_path)
    assert card["perturbation"] == {"seed": 1, "note": None}
    assert "perturbation.note" in card["unknown"]
    assert "/data/lab" not in json.dumps(card)


# -- every free-text field of run.json and dataset.json: left out, or refused by name -------------

LEAKY_VALUES = ["/home/otheruser/x", "gpu01.lab.example.edu", "zz0000@login.example.edu"]
HOST = LEAKY_VALUES[1]
NOT_WRITTEN = "The capsule was not written: "


def test_a_run_of_registered_code_names_it_in_the_experiment_and_never_its_folder(
    run_copy: Path,
) -> None:
    """``experiment.model.code`` is the clone folder's repository and commit when that is the
    commit the worker says it imported; anything else is ``null`` and listed as unknown."""
    commit = "0123456789" * 4
    folder = f"/data/lab/runs/coperceive-models/github.com/example-lab/example-model/{commit}"
    plain = _export(run_copy)
    assert plain["experiment"]["model"]["code"] is None
    assert "experiment.model.code" not in plain["unknown"]

    options = {"code_dir": folder, "code_package": "example_pkg"}
    _provenance_field("options", options)(run_copy)
    _provenance_field("code_commit", commit)(run_copy)
    capsule = _export(run_copy)
    assert capsule["experiment"]["model"]["code"] == {
        "forge": "github",
        "owner": "example-lab",
        "name": "example-model",
        "commit": commit,
        "package": "example_pkg",
    }
    assert "coperceive-models" not in json.dumps(capsule)
    assert validate_card(capsule) == [] and check_card(capsule) == []
    _provenance_field("options", {"code_dir": folder, "code_package": ""})(run_copy)
    capsule = _export(run_copy)
    assert "package" not in capsule["experiment"]["model"]["code"], "the plugin's default"
    assert validate_card(capsule) == [] and check_card(capsule) == []

    for code_commit, code_dir in ((None, folder), ("f" * 40, folder), (commit, "/data/other")):
        _provenance_field("options", {**options, "code_dir": code_dir})(run_copy)
        _provenance_field("code_commit", code_commit)(run_copy)
        capsule = _export(run_copy)
        assert capsule["experiment"]["model"]["code"] is None, (code_commit, code_dir)
        assert "experiment.model.code" in capsule["unknown"], (code_commit, code_dir)


def _provenance_field(key: str, value: object) -> Any:
    def change(root: Path) -> None:
        path = root / "predictions" / RUN / "run.json"
        run = json.loads(path.read_text(encoding="utf-8"))
        run["provenance"][key] = value
        path.write_text(json.dumps(run), encoding="utf-8")

    return change


def _dataset_field(key: str, value: str) -> Any:
    def change(root: Path) -> None:
        dataset = {"id": "synthetic", "version": "1", key: value}
        (root / "scenes" / "dataset.json").write_text(json.dumps(dataset), encoding="utf-8")

    return change


def _label_refusal(json_path: str, value: str) -> str | None:
    """A host name fits a label, so the leak scan refuses the capsule and names the field by
    its JSON path. A path or an account name does not fit a label: it is left out."""
    if value != HOST:
        return None
    return f"{NOT_WRITTEN}{json_path} contains a hostname or an account name"


def _plugin_refusal(value: str) -> str:
    """The plugin name is copied as recorded. A host name fits a name, so the leak scan refuses
    it; a path or an account name does not fit a name, so the schema refuses it. Both name
    the field by its JSON path."""
    if value == HOST:
        return f"{NOT_WRITTEN}$.experiment.model.plugin contains a hostname or an account name"
    return f"{NOT_WRITTEN}$.experiment.model.plugin: does not match "


def _model_refusal(value: str) -> str:
    """The model the run records must be the one its job spec plans; the check that ties the
    two together refuses any other value and names both."""
    return (
        f"plans model default, but run {RUN} ran {value}: it belongs to another plan. Pass "
        "--job-spec with the job spec of this run."
    )


def _free_text_cases() -> list[Any]:
    cases: list[Any] = []
    for index, value in enumerate(LEAKY_VALUES):
        fields: list[tuple[str, Any, tuple[str, ...] | None, str, str | None]] = [
            # (case, change, where the capsule leaves it out, its unknown entry, the text the
            # refusal holds; None: the capsule is written without the value)
            (
                "plugin_version",
                _provenance_field("plugin_version", value),
                ("experiment", "model", "plugin_version"),
                "experiment.model.plugin_version",
                _label_refusal("$.experiment.model.plugin_version", value),
            ),
            (
                "eval_noise",
                _provenance_field("eval_noise", value),
                ("run", "eval_noise"),
                "run.eval_noise",
                _label_refusal("$.run.eval_noise", value),
            ),
            (
                "trained_with_noise",
                _provenance_field("trained_with_noise", {"xyz_std": value}),
                ("run", "trained_with_noise"),
                "run.trained_with_noise",
                _label_refusal("$.run.trained_with_noise[0].value", value),
            ),
            (
                "loaded_model",
                _provenance_field("loaded_model", value),
                ("run", "loaded_model"),
                "run.loaded_model",
                _label_refusal("$.run.loaded_model", value),
            ),
            ("model", _provenance_field("model", value), None, "-", _model_refusal(value)),
            ("plugin", _provenance_field("plugin", value), None, "-", _plugin_refusal(value)),
            # The run's option values are never copied: the job spec's options are the record.
            ("options", _provenance_field("options", {"extra_root": value}), None, "-", None),
            (
                "dataset.id",
                _dataset_field("id", value),
                ("experiment", "dataset", "id"),
                "dataset.id",
                None,
            ),
            (
                "dataset.version",
                _dataset_field("version", value),
                ("experiment", "dataset", "version"),
                "dataset.version",
                None,
            ),
        ]
        cases.extend(pytest.param(value, *field[1:], id=f"{field[0]}-{index}") for field in fields)
    return cases


@pytest.mark.parametrize(("value", "change", "where", "unknown", "refused"), _free_text_cases())
def test_a_path_host_or_account_in_a_free_text_field_never_reaches_the_capsule(
    run_copy: Path,
    value: str,
    change: Any,
    where: tuple[str, ...] | None,
    unknown: str,
    refused: str | None,
) -> None:
    change(run_copy)
    if refused is not None:
        with pytest.raises(ReproError, match=re.escape(refused)):
            _export(run_copy)
        return
    capsule = _export(run_copy)
    assert value not in json.dumps(capsule)
    assert leaks(capsule) == []
    if where is not None:
        found: Any = capsule
        for key in where:
            found = found[key]
        assert found is None
        assert unknown in capsule["unknown"]


# -- the bounded, streamed reads -----------------------------------------------------------------


def test_a_file_over_its_bound_is_refused_and_a_missing_one_named(tmp_path: Path) -> None:
    path = tmp_path / "big.bin"
    path.write_bytes(b"x" * 2048)
    with pytest.raises(ReproError, match="is over 1024 bytes. do this"):
        digest_file(path, 1024, "The file", "do this")
    digest = digest_file(path, 2048, "The file", "do this")
    assert digest.sha256 == hashlib.sha256(b"x" * 2048).hexdigest() and digest.size == 2048
    with pytest.raises(ReproError, match="The file is not at .*missing.bin. do this"):
        digest_file(tmp_path / "missing.bin", 1024, "The file", "do this")
    with pytest.raises(ReproError, match="is not a regular file"):
        digest_file(tmp_path, 1024, "The file", "do this")


def test_box_digests_skip_a_scene_without_boxes(run_copy: Path) -> None:
    run_dir = run_copy / "predictions" / RUN
    (run_dir / "empty").mkdir()
    assert [item["scene_id"] for item in box_digests(run_dir)] == ["coop"]


def test_a_scored_scene_whose_boxes_are_gone_is_refused(run_copy: Path) -> None:
    """Its metrics.json counts predictions, so the capsule would state scores for boxes it
    does not fingerprint."""
    (run_copy / "predictions" / RUN / "coop" / "boxes.parquet").unlink()
    with pytest.raises(ReproError, match="The boxes of scene coop are not at .* counts"):
        _export(run_copy)


# -- the capsule inside a bundle -----------------------------------------------------------------


def _bundle(root: Path, out: Path, **changes: object) -> Path:
    request = BundleExportRequest(
        run_id=RUN,
        scenes_root=root / "scenes",
        predictions_root=root / "predictions",
        out=out,
        capsule=True,
        created_utc="2026-12-01T00:00:00Z",
    )
    return export_bundle(replace(request, **changes))


def test_the_bundle_carries_the_capsule_byte_for_byte(finished_run: Path, tmp_path: Path) -> None:
    alone = tmp_path / "capsule.json"
    _cli(finished_run, alone)
    bundle = _bundle(finished_run, tmp_path / "run.cpbundle")
    with zipfile.ZipFile(bundle) as archive:
        inside = archive.read("repro/card.json")
        manifest = json.loads(archive.read("bundle.json"))
    assert inside == alone.read_bytes()
    entry = next(item for item in manifest["contents"] if item["path"] == "repro/card.json")
    assert entry["sha256"] == hashlib.sha256(inside).hexdigest()
    opened = open_bundle(bundle, data_root=tmp_path / "data")
    assert (opened.root / "repro" / "card.json").read_bytes() == inside


def test_a_bundle_without_capsule_still_carries_a_version_1_card(
    finished_run: Path, tmp_path: Path
) -> None:
    bundle = _bundle(finished_run, tmp_path / "v1.cpbundle", capsule=False)
    with zipfile.ZipFile(bundle) as archive:
        card = json.loads(archive.read("repro/card.json"))
    assert card["schema_version"] == 1


def test_a_capsule_the_bundle_scrubber_would_change_stops_the_bundle(
    finished_run: Path, tmp_path: Path
) -> None:
    with pytest.raises(BundleExportError, match=r"the capsule's \$\..* holds a value"):
        _bundle(finished_run, tmp_path / "marked.cpbundle", extra_markers=("coop",))
    assert not (tmp_path / "marked.cpbundle").exists()


def test_a_bundle_capsule_needs_the_job_spec(run_copy: Path, tmp_path: Path) -> None:
    (run_copy / "predictions" / ".slurm" / f"{RUN}.job.json").unlink()
    with pytest.raises(BundleExportError, match="No job spec for run r1"):
        _bundle(run_copy, tmp_path / "none.cpbundle")


def test_a_bundle_capsule_names_a_missing_scenes_listing(run_copy: Path, tmp_path: Path) -> None:
    (run_copy / "predictions" / ".slurm" / f"{RUN}.scenes.txt").unlink()
    with pytest.raises(BundleExportError) as caught:
        _bundle(run_copy, tmp_path / "none.cpbundle")
    message = str(caught.value)
    assert message.startswith("No listing of the staged scene files for run r1")
    assert f"{RUN}.scenes.txt is missing" in message


# -- a run without a job spec (a run an earlier version of the desktop app submitted) -------------


def test_a_run_without_a_job_spec_gets_a_capsule_without_a_job_when_allowed(
    run_copy: Path, tmp_path: Path
) -> None:
    """An earlier desktop app wrote no job spec. With --allow-no-job-spec the capsule describes the
    run, its scores and its code commit included, and cannot be run again (``job`` null)."""
    slurm = run_copy / "predictions" / ".slurm"
    for name in (f"{RUN}.job.json", f"{RUN}.scenes.txt"):
        (slurm / name).unlink()
    commit = "0123456789abcdef0123456789abcdef01234567"
    path = run_copy / "predictions" / RUN / "run.json"
    run = json.loads(path.read_text(encoding="utf-8"))
    run["provenance"]["git_commit"] = commit
    path.write_text(json.dumps(run), encoding="utf-8")
    out = tmp_path / "capsule.json"
    _cli(run_copy, out, "--allow-no-job-spec", "--time-limit", "01:00:00", "--gpus", "gpu:1")
    text = out.read_text(encoding="utf-8")
    capsule: Capsule = json.loads(text)
    assert capsule["schema_version"] == 2
    assert capsule["job"] is None
    assert validate_card(capsule) == []
    assert _schema_problems(capsule) == []
    assert check_card(capsule) == []
    assert check_card(capsule, predictions=run_copy / "predictions", run_id=RUN) == []
    assert leaks(capsule) == []
    assert str(run_copy) not in text
    assert capsule["id"] == card_id(capsule)
    assert capsule["resources"] == {"gpus": "gpu:1", "time": "01:00:00", "memory": None}
    assert capsule["experiment"]["split"]["listing_sha256"] is None
    assert "experiment.split.listing_sha256" in capsule["unknown"]
    assert "job" in capsule["unknown"]
    assert "resources.memory" in capsule["unknown"]
    assert "resources.time" not in capsule["unknown"]
    # What the app's version 1 card of a built-in run lacked: the scores and the commit.
    assert capsule["results"]["summary"]["scenes_evaluated"] == 1
    assert capsule["code"]["git_commit"] == commit
    assert capsule["run"]["code"]["plugin_commit"] == commit
    assert capsule["checkpoint"]["sha256"] == _sha256(run_copy / "weights" / "ck.zip")


def test_a_job_spec_that_is_there_still_wins_over_allow_no_job_spec(
    finished_run: Path, tmp_path: Path
) -> None:
    """The flag only lets a run without a job spec through: with one, the capsule is the same
    file as without the flag, and the job spec's request wins over --time-limit."""
    plain, allowed = tmp_path / "plain.json", tmp_path / "allowed.json"
    _cli(finished_run, plain)
    _cli(finished_run, allowed, "--allow-no-job-spec", "--time-limit", "09:59:00")
    assert allowed.read_bytes() == plain.read_bytes()
    assert json.loads(allowed.read_text(encoding="utf-8"))["job"] is not None


def test_a_job_spec_that_was_named_is_still_needed_with_allow_no_job_spec(
    run_copy: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = run_copy / "elsewhere" / f"{RUN}.job.json"
    _refused(run_copy, tmp_path, "--allow-no-job-spec", "--job-spec", str(missing))
    assert f"No job spec for run {RUN}" in capsys.readouterr().err


def test_allow_no_job_spec_is_an_option_of_capsule_only(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "c.json"
    err = _refusal(["repro", "export", RUN, "--out", str(out), "--allow-no-job-spec"], capsys)
    assert "--allow-no-job-spec is used with --capsule" in err
    assert not out.exists()


# -- the desktop app's command, on the folder a job an earlier app submitted leaves ---------------

APP_COMMAND = Path(__file__).parent / "fixtures" / "capsule_command" / "cases.json"


def test_the_app_command_gives_a_run_the_app_submitted_its_scores_and_commit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The command the desktop app runs (the first shared case, with this test's folders) on
    what a job an earlier app submitted leaves: ``<out>/<plan id>/`` with ``run.json``, each scene's
    boxes and ``metrics.json`` and the job's ``environment.json``, and ``<out>/work/``, with no
    ``.slurm`` folder and no job spec. The base refused the command (``--allow-no-job-spec``
    was unknown), and its version 1 card of such a run had no score and no commit."""
    case = json.loads(APP_COMMAND.read_text(encoding="utf-8"))["cases"][0]
    plan_id, expect = case["plan_id"], case["expect"]
    scenes = tmp_path / "scenes"
    write_scene(replace(cooperative_scene(), scene_id="coop"), scenes / "coop")
    weights = tmp_path / "ckpt" / "net.pth"
    weights.parent.mkdir()
    weights.write_bytes(b"synthetic checkpoint bytes\n" * 64)
    out = tmp_path / "results" / "runs" / plan_id
    # The job's run line and its scoring line, as the app's job script writes them.
    _main_ok(
        [
            *("model", "run", "--manifest", str(CHECKPOINT_MANIFEST), "--scenes", str(scenes)),
            *("--out", str(out), "--run-id", plan_id, "--option", f"checkpoint={weights}"),
            *("--work", str(tmp_path / "scratch" / "work")),
        ]
    )
    _main_ok(["eval", "run", plan_id, "--root", str(scenes), "--predictions", str(out)])
    commit = "0123456789abcdef0123456789abcdef01234567"
    run_json = out / plan_id / "run.json"
    run = json.loads(run_json.read_text(encoding="utf-8"))
    run["provenance"]["git_commit"] = commit
    run_json.write_text(json.dumps(run), encoding="utf-8")
    environment = {
        "schema": "coperceive-environment",
        "schema_version": 1,
        "python": "3.12.1",
        "key_packages": {"numpy": "2.1.0"},
        "pip_freeze_sha256": "cd" * 32,
        "modules": [],
        "container_image_digest": None,
        "cuda": "12.4",
        "driver": "550.54",
    }
    (out / plan_id / "environment.json").write_text(json.dumps(environment), encoding="utf-8")
    (out / "work").mkdir()
    (out / "work" / "worker.log").write_text("synthetic log\n", encoding="utf-8")
    assert not (out / ".slurm").exists()

    # The app's argv after the profile's coperceive command, with this test's folders.
    folders: dict[str, str] = {
        expect["scenes"]: str(scenes),
        case["output_dir"]: str(out),
        expect["checkpoint"]: str(weights),
    }
    words: list[str] = expect["argv"][len(case["coperceive_command"]) :]
    argv = [folders.get(word, word) for word in words]
    assert sorted(set(argv) & set(folders.values())) == sorted(folders.values())
    before = sorted(path.relative_to(out) for path in out.rglob("*"))
    capsys.readouterr()
    main(argv)
    text = capsys.readouterr().out
    assert sorted(path.relative_to(out) for path in out.rglob("*")) == before, "writes nothing"
    capsule: Capsule = json.loads(text)
    assert capsule["schema_version"] == 2
    assert capsule["job"] is None
    assert "job" in capsule["unknown"]
    assert check_card(capsule) == []
    assert check_card(capsule, predictions=out, run_id=plan_id) == []
    assert leaks(capsule) == []
    assert str(tmp_path) not in text
    assert capsule["resources"]["time"] == expect["time_limit"]
    assert capsule["results"]["summary"]["scenes_evaluated"] == 1
    assert capsule["code"]["git_commit"] == commit
    assert capsule["run"]["code"]["plugin_commit"] == commit
    assert capsule["checkpoint"]["sha256"] == _sha256(weights)
    assert capsule["environment"]["python"] == "3.12.1"
