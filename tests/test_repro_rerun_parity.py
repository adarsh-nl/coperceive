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

The app column: the desktop app reruns the same capsule into its own script.
``src-tauri/tests/plan_parity.rs`` maps each case's job spec, as ``rerun_app_jobs.json``
holds it, onto the app's plan and holds the render to the case's committed app script byte for
byte. This file holds ``rerun_app_jobs.json`` to the job spec the CLI writes now (apart from
the fields that change with every commit or manifest edit, which the app's rerun does not
read), and the CLI's rerun script to that app script through ``allowed_differences.json``.
"""

from __future__ import annotations

import contextlib
import getpass
import hashlib
import io
import json
import shlex
import shutil
import socket
import subprocess
from pathlib import Path
from typing import Any

import pytest
from coperceive.cli import main
from coperceive.models import commands as model_commands
from coperceive.models import slurm
from coperceive.models.batch import RunOptions
from coperceive.models.slurm import SlurmPlan
from coperceive.models.spec import Manifest, ModelSpec
from coperceive.repro.capsule import card_id, experiment_id, overrides_text
from coperceive.repro.export import check_card

from tests.test_plan_parity import (
    CASES,
    LEDGER,
    PARITY,
    _app_script,
    _applies,
    _case,
    _cli_script,
    _code_root,
    _entry_matches,
    _fixture_repair_installed,
    _logical,
    _one_sided_lines,
    _parse,
    _run_line,
    _under,
)
from tests.test_repro_capsule import capsule

RERUN: dict[str, Any] = json.loads((PARITY / "rerun_cases.json").read_text(encoding="utf-8"))
APP_JOBS_PATH = PARITY / "rerun_app_jobs.json"


def _app_jobs() -> dict[str, Any]:
    if not APP_JOBS_PATH.is_file():
        return {}
    return json.loads(APP_JOBS_PATH.read_text(encoding="utf-8"))["jobs"]


def _app_column(job: dict[str, Any]) -> dict[str, Any]:
    """The job spec as ``rerun_app_jobs.json`` holds it: the commit of the checkout that
    planned it, the script's hash and the bindings' hashes are null, because they change
    with every commit or manifest edit and the app's rerun reads none of them."""
    held: dict[str, Any] = json.loads(json.dumps(job))
    held["renderer"]["coperceive_commit"] = None
    held["script_sha256"] = None
    for binding in held["bindings"]:
        binding["sha256"] = None
    return held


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
    if "array" in job:  # the run was one task of a job array
        card["run"]["scheduler"]["array_task_id"] = job["array"]["task_index"]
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
    with contextlib.redirect_stdout(captured), _fixture_repair_installed():
        main(["repro", "rerun", str(capsule_path), *binds, *more])
    text = captured.getvalue()
    return text[text.index("#!/bin/bash") :]


def test_the_rerun_cases_are_every_plan_parity_case() -> None:
    """A case added to ``cases.json`` is held by the rerun too, or this fails: every case
    has a job spec."""
    assert [item["case"] for item in RERUN["cases"]] == [i["name"] for i in CASES["cases"]]


@pytest.mark.parametrize("name", [item["name"] for item in CASES["cases"] if "repair" in item])
def test_the_job_spec_of_a_case_with_a_repair_holds_it_as_given(name: str, tmp_path: Path) -> None:
    """The plan of a repaired run writes the job script and a job spec, whose ``repair`` is
    the case's: the options in the order of the command, and the ones the method checked."""
    case = _case(name)
    _cli_script(case, tmp_path)
    (script,) = tmp_path.rglob("*.sbatch")
    assert script.name == f"{CASES['run_id']}.sbatch"
    (spec,) = tmp_path.rglob("*.job.json")
    repair = json.loads(spec.read_text(encoding="utf-8"))["repair"]
    given = [f"{row['name']}={row['value']}" for row in repair["given"]]
    assert given == case["repair"]["options"]
    assert sorted(given) != given
    assert [f"{row['name']}={row['value']}" for row in repair["options"]] == sorted(given)
    assert (repair["name"], repair["version"]) == (case["repair"]["name"], "0")


def test_every_rerun_case_has_its_app_column() -> None:
    """Each case names the app script its app rerun must give, which is the case's committed
    app render (held to the CLI's script through allowed_differences.json), and
    ``rerun_app_jobs.json`` holds the job spec the app reruns it from, for exactly these
    cases."""
    for item in RERUN["cases"]:
        assert item.get("app") == f"app/{item['case']}.sbatch", item
        assert (PARITY / item["app"]).is_file(), item
    assert sorted(_app_jobs()) == sorted(item["case"] for item in RERUN["cases"])


def _plan_case(
    case: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[str, dict[str, Any], dict[str, Any], Path]:
    """The CLI's script for ``case``, the arguments ``plan_sbatch`` was called with, the job
    spec it wrote and the folder it wrote both in."""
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
    folder = Path(planned["out_root"]) / ".slurm"
    job_path = folder / f"{CASES['run_id']}.job.json"
    assert job_path.is_file(), f"case {case['name']} planned no job spec"
    job: dict[str, Any] = json.loads(job_path.read_text(encoding="utf-8"))
    return cli, planned, job, folder


@pytest.mark.parametrize("name", [item["case"] for item in RERUN["cases"]])
def test_a_capsule_of_each_parity_case_is_run_again_into_the_clis_script(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _case(name)
    cli, planned, job, folder = _plan_case(case, tmp_path, monkeypatch)
    run_id = str(CASES["run_id"])
    # The app column's input: the job spec the app reruns this case from is the CLI's.
    held = _app_column(job)
    assert _app_jobs().get(name) == held, (
        f"case {name}: rerun_app_jobs.json does not hold the CLI's job spec, which is now\n"
        + json.dumps(held, sort_keys=True)
    )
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
    # The app column: the app's rerun of this capsule gives the committed app script (the
    # Rust side holds that byte for byte), and every line only one of the two scripts has
    # is a listed, explained difference.
    entries = [entry for entry in LEDGER["lines"] if _applies(entry, name)]
    one_sided = _one_sided_lines(_logical(again, tmp_path, _code_root(case)), _app_script(name))
    unlisted = [
        f"  {side}: {line}"
        for side, line in one_sided
        if not any(_entry_matches(entry, side, line) for entry in entries)
    ]
    assert not unlisted, f"case {name}: rerun lines not in allowed_differences.json:\n" + (
        "\n".join(unlisted)
    )

    fresh = _rerun(capsule_path, binds)

    new_id = run_id + str(RERUN["new_run_id_suffix"])
    assert (folder / f"{new_id}.sbatch").is_file()
    assert fresh != again
    assert _logical(fresh.replace(new_id, run_id), tmp_path, _code_root(case)) == cli


def test_a_plain_option_before_the_checkpoint_keeps_its_place_in_both_reruns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``model run --slurm`` keeps its options in the order given, and so do its job spec and
    ``repro rerun``. The job of a CoBEVT run that gives ``trust_checkpoint_pickle`` before the
    checkpoint is the ``no_raw_root`` job with that option first, which the Rust parity test
    reruns in the app (``plain_option_first`` in rerun_cases.json); the CLI's rerun of it
    passes the options in that order, and its run line is, field by field, the app's run line
    that the Rust test holds the app's script to."""
    variant: dict[str, Any] = RERUN["plain_option_first"]
    name = str(variant["case"])
    case = {**_case(name), "extras": ["trust_checkpoint_pickle=true"], "options_first": True}
    cli, planned, job, folder = _plan_case(case, tmp_path, monkeypatch)
    expected = json.loads(json.dumps(_app_jobs()[name]))
    expected["options"] = [variant["option"], *expected["options"]]
    assert _app_column(job) == expected

    run_id = str(CASES["run_id"])
    options: RunOptions = planned["options"]
    capsule_path = tmp_path / "capsule.json"
    capsule_path.write_text(
        json.dumps(_capsule_of(job, folder, options.options["checkpoint"])), encoding="utf-8"
    )
    again = _logical(_rerun(capsule_path, _binds(job, planned), "--run-id", run_id), tmp_path)
    assert again == cli

    root, checkpoint = str(case["root"]), str(case["checkpoint"])
    staged = {
        "$SCRATCH/scenes": f"{root}/scenes",
        "$SCRATCH/out": "<SCRATCH>/out",
        "$SCRATCH/work": "<SCRATCH>/work",
        "$STAGING": "0",
        f"$SCRATCH/checkpoints/checkpoint/{Path(checkpoint).name}": checkpoint,
    }
    line = variant["app_run_line"]
    (app_line,) = [
        text
        for text in _app_script(name).replace(line["from"], line["to"]).splitlines()
        if " -m coperceive model run " in text
    ]
    _, _, ns_cli = _parse(_run_line(again), staged)
    _, _, ns_app = _parse(app_line, {"$SCRATCH_DIR/work": "<SCRATCH>/work"})
    assert [option.partition("=")[0] for option in ns_cli.option] == [
        "trust_checkpoint_pickle",
        "checkpoint",
    ]
    excused = set(LEDGER["argv_fields"])
    cli_fields = {key: value for key, value in vars(ns_cli).items() if key not in excused}
    app_fields = {key: value for key, value in vars(ns_app).items() if key not in excused}
    assert cli_fields == app_fields


def test_a_capsules_config_overrides_run_again_unchanged_in_both_reruns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A rerun repeats the recorded job, its config overrides included. The capsule states
    them in ``experiment.config.overrides`` and in the job's ``config_overrides`` option,
    and the card check (which the app runs too, when it opens the file) holds the two equal.
    Bash gives ``model run`` exactly the recorded bytes from the CLI's rerun and from the
    app's script (which the Rust parity test holds the app's rerun to), although the text
    holds spaces, quotes, ``$HOME``, a backtick command, a leading ``-`` and a non-ASCII
    letter."""
    name = "config_overrides"
    case = _case(name)
    _, planned, job, folder = _plan_case(case, tmp_path, monkeypatch)
    (text,) = [row["value"] for row in job["options"] if row["name"] == name]
    assert case["extras"] == [f"{name}={text}"]
    options: RunOptions = planned["options"]
    card = _capsule_of(job, folder, options.options["checkpoint"])
    assert overrides_text(card["experiment"]["config"]["overrides"]) == text
    capsule_path = tmp_path / "capsule.json"
    capsule_path.write_text(json.dumps(card), encoding="utf-8")

    again = _rerun(capsule_path, _binds(job, planned), "--run-id", str(CASES["run_id"]))

    for script in (again, _app_script(name)):
        line = _run_line(script)
        assert shlex.split(line).count(f"{name}={text}") == 1, line
        if shutil.which("bash") is not None:
            show = "show() { printf '%s\\0' \"$@\"; }\nshow " + line
            done = subprocess.run(["bash", "-c", show], capture_output=True, check=True)
            words = done.stdout.decode("utf-8").split("\0")
            assert words.count(f"{name}={text}") == 1, words
