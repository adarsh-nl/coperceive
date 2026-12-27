# SPDX-License-Identifier: Apache-2.0
# pyright: reportPrivateUsage=false
"""Rerun parity: a capsule of each plan parity case gives the CLI's job script again.

For each case of ``tests/fixtures/plan_parity/rerun_cases.json`` the case of ``cases.json``
is planned with ``coperceive model run --slurm`` (never submitted), its job spec is put into
a synthetic capsule with the fingerprints ``repro export --capsule`` would fill in, and
``coperceive repro rerun`` runs it again with every name bound to the path the case was
planned with. The rerun must write the CLI's script byte for byte under the same run id, and
the same script with only the run id's tokens changed under its default new run id. Nothing
here submits a job.
"""

from __future__ import annotations

import contextlib
import getpass
import hashlib
import io
import json
import socket
from pathlib import Path
from typing import Any

import pytest
from coperceive.cli import main
from coperceive.models import commands as model_commands
from coperceive.models import slurm
from coperceive.models.batch import RunOptions
from coperceive.models.slurm import SlurmPlan
from coperceive.models.spec import Manifest, ModelSpec
from coperceive.repro.capsule import card_id, experiment_id
from coperceive.repro.export import check_card

from tests.test_plan_parity import CASES, PARITY, _case, _cli_script, _code_root, _logical, _under
from tests.test_repro_capsule import capsule

RERUN: dict[str, Any] = json.loads((PARITY / "rerun_cases.json").read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def fixed_runtime_markers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the account, host and home the capsule check's leak scan reads from this machine."""
    monkeypatch.setattr(getpass, "getuser", lambda: "zz9999")
    monkeypatch.setattr(socket, "gethostname", lambda: "node042.cluster.example")
    monkeypatch.setattr(socket, "getfqdn", lambda: "node042.cluster.example")
    monkeypatch.setenv("USER", "zz9999")
    monkeypatch.setenv("LOGNAME", "zz9999")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _capsule_of(job: dict[str, Any], folder: Path, checkpoint: str | None) -> dict[str, Any]:
    """A capsule around ``job`` that passes the card check, with the scenes and raw listings
    beside the script and the staged checkpoint fingerprinted, as the exporter fills them.
    The case's scenes folder has no dataset file, and no scene of the run is scored, so the
    dataset hash and the evaluation block are null (``tests/test_repro_rerun.py`` holds
    the checks of both). The job's config overrides are the experiment's, as exported."""
    run_id = str(job["run_id"])
    bindings = {str(item["name"]): item for item in job["bindings"]}
    listing = _sha256(folder / f"{run_id}.scenes.txt")
    bindings["scenes"]["sha256"] = listing
    if "raw" in bindings and (folder / f"{run_id}.raw.txt").is_file():
        bindings["raw"]["sha256"] = _sha256(folder / f"{run_id}.raw.txt")
    card = capsule()
    empty: dict[str, object] = {"file_name": None, "sha256": None, "md5": None, "size_bytes": None}
    fingerprint = dict(empty)
    if checkpoint is not None:
        data = Path(checkpoint).read_bytes()
        fingerprint = {
            "file_name": Path(checkpoint).name,
            "sha256": hashlib.sha256(data).hexdigest(),
            "md5": hashlib.md5(data, usedforsecurity=False).hexdigest(),
            "size_bytes": len(data),
        }
        bindings["option-checkpoint"]["sha256"] = fingerprint["sha256"]
    card["checkpoint"] = dict(fingerprint)
    card["experiment"]["checkpoint"] = dict(fingerprint)
    card["experiment"]["split"]["listing_sha256"] = listing
    card["experiment"]["model"]["manifest_sha256"] = bindings["manifest"]["sha256"]
    for dataset in (card["dataset"], card["experiment"]["dataset"]):
        dataset["manifest_sha256"] = None
    card["experiment"]["eval"] = {"preset": None, "protocol": None, "config_sha256": None}
    # The job carries the experiment's config overrides as one option; the exporter writes
    # both from that value (the capsule check holds them equal), and none without it.
    card["experiment"]["config"]["overrides"] = []
    for row in job["options"]:
        if row["name"] == "config_overrides":
            card["experiment"]["config"]["overrides"] = json.loads(row["value"])
    card["job"] = job
    card["run"]["run_id"] = run_id
    card["experiment"]["id"] = experiment_id(card["experiment"])
    card["id"] = card_id(card)
    assert check_card(card) == []
    return card


def _binds(job: dict[str, Any], planned: dict[str, Any]) -> list[str]:
    """``--bind`` for every name of ``job``, each to the path the case was planned with."""
    options: RunOptions = planned["options"]
    manifest: Manifest = planned["manifest"]
    paths: dict[str, object] = {
        "manifest": manifest.source,
        "scenes": planned["scenes_root"],
        "out": planned["out_root"],
        "python": planned["python"],
        "logs": planned["logs_dir"],
        "results": planned["results_dir"],
        "coperceive": planned["root"],
        "raw": options.raw_root,
        "artifacts": options.artifacts_dir,
        "eval_config": options.eval_config,
        "plugin_python": options.plugin_python,
    }
    paths.update({f"media-{n}": root for n, root in enumerate(options.media_roots, start=1)})
    for row in job["options"]:
        if isinstance(row["value"], dict):
            paths[str(row["value"]["binding"])] = options.options[str(row["name"])]
    names = [str(item["name"]) for item in job["bindings"]]
    return [word for name in names for word in ("--bind", f"{name}={paths[name]}")]


def _rerun(capsule_path: Path, binds: list[str], *more: str) -> str:
    captured = io.StringIO()
    with contextlib.redirect_stdout(captured):
        main(["repro", "rerun", str(capsule_path), *binds, *more])
    text = captured.getvalue()
    return text[text.index("#!/bin/bash") :]


def test_the_rerun_cases_are_every_plan_parity_case() -> None:
    """A case added to ``cases.json`` is held by the rerun too, or this fails. The only
    exceptions are the cases of ``no_job_spec``, each with its reason; the next test holds
    each of them to it."""
    excepted = {item["case"] for item in RERUN["no_job_spec"]}
    names = [item["name"] for item in CASES["cases"]]
    assert excepted <= set(names)
    assert [item["case"] for item in RERUN["cases"]] == [n for n in names if n not in excepted]


@pytest.mark.parametrize(
    "item", RERUN["no_job_spec"], ids=[i["case"] for i in RERUN["no_job_spec"]]
)
def test_a_case_without_a_rerun_really_has_no_job_spec(
    item: dict[str, Any], tmp_path: Path
) -> None:
    """An excepted case is one whose plan writes the job script and no job spec, for the
    reason the exception gives; once such a run has a job spec, the case must move to
    ``cases``."""
    case = _case(item["case"])
    assert "repair" in case and "--repair" in item["why"], item
    _cli_script(case, tmp_path)
    (script,) = tmp_path.rglob("*.sbatch")
    assert script.name == f"{CASES['run_id']}.sbatch"
    assert not list(tmp_path.rglob("*.job.json")), item


@pytest.mark.parametrize("name", [item["case"] for item in RERUN["cases"]])
def test_a_capsule_of_each_parity_case_is_run_again_into_the_clis_script(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _case(name)
    if case.get("ckpt_root", True) is not False:
        # Griffin's ckpt_root option names a folder: it must exist for the job spec to say so.
        _under(tmp_path, case.get("ckpt_root", f"{case['root']}/ckpts")).mkdir(parents=True)
    calls: list[dict[str, Any]] = []
    real = model_commands.plan_sbatch

    def recording(manifest: Manifest, spec: ModelSpec, **kwargs: Any) -> SlurmPlan:
        calls.append({"manifest": manifest, "root": slurm.coperceive_root(), **kwargs})
        return real(manifest, spec, **kwargs)

    monkeypatch.setattr(model_commands, "plan_sbatch", recording)
    cli = _cli_script(case, tmp_path)
    (planned,) = calls
    run_id = str(CASES["run_id"])
    folder = Path(planned["out_root"]) / ".slurm"
    job_path = folder / f"{run_id}.job.json"
    assert job_path.is_file(), f"case {name} planned no job spec"
    job: dict[str, Any] = json.loads(job_path.read_text(encoding="utf-8"))
    options: RunOptions = planned["options"]
    names = {str(item["name"]) for item in job["bindings"]}
    staged = options.options.get("checkpoint") if "option-checkpoint" in names else None
    capsule_path = tmp_path / "capsule.json"
    capsule_path.write_text(json.dumps(_capsule_of(job, folder, staged)), encoding="utf-8")
    binds = _binds(job, planned)
    script = (folder / f"{run_id}.sbatch").read_bytes()

    again = _rerun(capsule_path, binds, "--run-id", run_id)

    assert (folder / f"{run_id}.sbatch").read_bytes() == script
    assert _logical(again, tmp_path, _code_root(case)) == cli

    fresh = _rerun(capsule_path, binds)

    new_id = run_id + str(RERUN["new_run_id_suffix"])
    assert (folder / f"{new_id}.sbatch").is_file()
    assert fresh != again
    assert _logical(fresh.replace(new_id, run_id), tmp_path, _code_root(case)) == cli
