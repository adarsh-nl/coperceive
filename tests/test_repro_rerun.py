# SPDX-License-Identifier: Apache-2.0
"""``coperceive repro rerun``: the job of a capsule, planned again from its job spec.

Each run here is made with the fake plugin on a synthetic scene: planned with ``model run
--slurm`` (nothing is submitted), then run and scored on this machine, and exported as a
capsule. The checkpoint is a few synthetic bytes. Only a fake ``sbatch`` on ``PATH`` is ever
called; no value comes from a real run.
"""

from __future__ import annotations

import getpass
import json
import os
import shlex
import shutil
import socket
import stat
import subprocess
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from coperceive.cli import main
from coperceive.code_state import CodeState
from coperceive.evaluation.predictions import read_run_meta, write_run
from coperceive.evaluation.presets import get_preset
from coperceive.models.batch import RunOptions
from coperceive.models.slurm import (
    EstimatePart,
    PinnedTime,
    SlurmError,
    SlurmPlan,
    coperceive_root,
    estimate_from_runs,
    plan_sbatch,
)
from coperceive.models.spec import load_manifest, select_model
from coperceive.repro import rerun
from coperceive.repro.capsule import card_id, experiment_id
from coperceive.repro.rerun import parse_bindings
from coperceive.repro.schema import ReproError
from coperceive.store import read_scene, write_scene

from tests.cooperative import cooperative_scene
from tests.fake_model_plugin import MANIFEST as FAKE

CHECKPOINT_MANIFEST = FAKE.with_name("model-checkpoint.yaml")
RUN = "r1"
PYTHON = "/opt/venv/bin/python"
SCRATCH = "/scratch/$USER/$SLURM_JOB_ID"


def _home(cls: type[Path]) -> Path:
    return Path("/home/zz9999")


def _pin_markers(patch: pytest.MonkeyPatch) -> None:
    """The account, host and home the leak scan reads from the machine it runs on."""
    patch.setattr(getpass, "getuser", lambda: "zz9999")
    patch.setattr(socket, "gethostname", lambda: "node042.cluster.example")
    patch.setattr(socket, "getfqdn", lambda: "node042.cluster.example")
    patch.setattr(Path, "home", classmethod(_home))
    patch.setenv("USER", "zz9999")
    patch.setenv("LOGNAME", "zz9999")
    for name in ("SLURM_JOB_ID", "CUDA_VISIBLE_DEVICES"):
        patch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def fixed_runtime_markers(monkeypatch: pytest.MonkeyPatch) -> None:
    _pin_markers(monkeypatch)


def _main_ok(argv: list[str]) -> None:
    try:
        main(argv)
    except SystemExit as exc:
        assert not exc.code, argv


@pytest.fixture
def finished(tmp_path: Path) -> Path:
    """A planned, run and scored job with its capsule at ``<tmp>/capsule.json``."""
    scenes = tmp_path / "scenes"
    write_scene(replace(cooperative_scene(), scene_id="coop"), scenes / "coop")
    weights = tmp_path / "weights" / "ck.zip"
    weights.parent.mkdir()
    weights.write_bytes(b"synthetic checkpoint bytes\n" * 64)
    common = [
        *("model", "run", "--manifest", str(CHECKPOINT_MANIFEST), "--scenes", str(scenes)),
        *("--out", str(tmp_path / "predictions"), "--run-id", RUN),
        *("--option", f"checkpoint={weights}", "--evaluate"),
    ]
    _main_ok(
        [
            *common,
            *("--slurm", "--slurm-partition", "test-partition", "--slurm-python", PYTHON),
            *("--slurm-logs", str(tmp_path / "logs"), "--slurm-results", str(tmp_path / "res")),
            *("--slurm-scratch-template", SCRATCH),
        ]
    )
    _main_ok(common)
    _main_ok(
        [
            *("repro", "export", RUN, "--capsule", "--root", str(scenes)),
            *("--predictions", str(tmp_path / "predictions")),
            *("--out", str(tmp_path / "capsule.json")),
        ]
    )
    return tmp_path


def _paths(root: Path) -> dict[str, str]:
    """The path of every binding of the capsule's job: the ones it was planned with."""
    return {
        "manifest": str(CHECKPOINT_MANIFEST),
        "scenes": str(root / "scenes"),
        "out": str(root / "predictions"),
        "python": PYTHON,
        "logs": str(root / "logs"),
        "results": str(root / "res"),
        "coperceive": str(coperceive_root()),
        "option-checkpoint": str(root / "weights" / "ck.zip"),
    }


def _rerun(
    root: Path,
    *more: str,
    capsule: Path | None = None,
    paths: Mapping[str, str | None] | None = None,
) -> None:
    """``repro rerun`` with the planned paths, each name in ``paths`` changed (``None``:
    left out)."""
    bound = {**_paths(root), **(paths or {})}
    binds = [word for name, path in bound.items() if path for word in ("--bind", f"{name}={path}")]
    main(["repro", "rerun", str(capsule or root / "capsule.json"), *binds, *more])


def _refused(
    root: Path, capsys: pytest.CaptureFixture[str], *more: str, **paths: str | None
) -> str:
    """The message of a refused rerun; nothing new is written under ``.slurm``."""
    return _refusal(root, capsys, more, None, paths)


def _refused_capsule(
    root: Path, capsys: pytest.CaptureFixture[str], capsule: Path, *more: str
) -> str:
    """The message of a refused rerun of another capsule, with the planned paths."""
    return _refusal(root, capsys, more, capsule, {})


def _refusal(
    root: Path,
    capsys: pytest.CaptureFixture[str],
    more: tuple[str, ...],
    capsule: Path | None,
    paths: Mapping[str, str | None],
) -> str:
    slurm = root / "predictions" / ".slurm"
    before = sorted(path.name for path in slurm.iterdir())
    with pytest.raises(SystemExit) as caught:
        _rerun(root, *more, capsule=capsule, paths=paths)
    assert caught.value.code == 1
    assert sorted(path.name for path in slurm.iterdir()) == before
    return capsys.readouterr().err


def _capsule(root: Path) -> dict[str, Any]:
    return json.loads((root / "capsule.json").read_text(encoding="utf-8"))


def _write_capsule(root: Path, document: dict[str, Any]) -> Path:
    """``document`` with its ids made from its content again, beside the original."""
    document["experiment"]["id"] = experiment_id(document["experiment"])
    document["id"] = card_id(document)
    path = root / "edited-capsule.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def _earlier_run(out: Path) -> None:
    """A run with a timing split under ``out``: a plan that estimates again would now take
    its ``--time`` and its opening comment from it."""
    meta = read_run_meta(out, RUN)
    assert meta.provenance is not None
    split = {
        "staging_s": 100.0,
        "conversion_s": 200.0,
        "inference_s": 70.0,
        "per_sample_s": 9.5,
        "wall_s": 300.0,
    }
    provenance = {**meta.provenance, "timings": split, "ended_utc": "2999-01-01T00:00:00Z"}
    write_run(out, "earlier", replace(meta, run_id="earlier", provenance=provenance), [])


# -- the same job command -------------------------------------------------------------------------


def test_the_same_bindings_and_run_id_give_the_same_script_whatever_runs_lie_under_out(
    finished: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = finished / "predictions"
    slurm = out / ".slurm"
    script = (slurm / f"{RUN}.sbatch").read_bytes()
    job_spec = (slurm / f"{RUN}.job.json").read_bytes()
    _earlier_run(out)
    assert estimate_from_runs(out, "fake", "default") == (9.5, 100.0, 200.0)
    capsys.readouterr()

    _rerun(finished, "--run-id", RUN)

    printed = capsys.readouterr()
    assert (slurm / f"{RUN}.sbatch").read_bytes() == script
    assert (slurm / f"{RUN}.job.json").read_bytes() == job_spec
    assert printed.out.endswith(script.decode("utf-8"))
    capsule = _capsule(finished)
    assert f"the script is the one capsule {capsule['id']} records, byte for byte" in printed.out
    time = capsule["job"]["slurm"]["time"]
    assert f"--time {time} pinned from capsule {capsule['id']}" in printed.out
    assert printed.err == ""
    record = json.loads((slurm / f"{RUN}.rerun.json").read_text(encoding="utf-8"))
    assert record == {
        "schema": "coperceive-rerun",
        "schema_version": 1,
        "capsule_id": capsule["id"],
        "experiment_id": capsule["experiment"]["id"],
        "rerun_of": RUN,
        "run_id": RUN,
        "script_sha256": capsule["job"]["script_sha256"],
        "same_script": True,
        "accepted_changes": [],
        "unchecked": [],
    }


def test_by_default_a_new_run_id_and_only_the_tokens_that_hold_it_differ(
    finished: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = finished / "predictions"
    original = (out / ".slurm" / f"{RUN}.sbatch").read_text(encoding="utf-8")
    _earlier_run(out)

    _rerun(finished)
    _rerun(finished)

    first = (out / ".slurm" / "r1-rerun-1.sbatch").read_text(encoding="utf-8")
    second = (out / ".slurm" / "r1-rerun-2.sbatch").read_text(encoding="utf-8")
    assert first != original
    assert first.replace("r1-rerun-1", RUN) == original
    assert second.replace("r1-rerun-2", RUN) == original
    assert "--run-id r1-rerun-1 " in first
    # A new run: no scene of it is on disk for run_batch to skip, and nothing ran.
    assert not (out / "r1-rerun-1").exists()
    assert "the script is the one" not in capsys.readouterr().out
    job = json.loads((out / ".slurm" / "r1-rerun-1.job.json").read_text(encoding="utf-8"))
    assert job["run_id"] == "r1-rerun-1"
    assert job["slurm"]["time"] == _capsule(finished)["job"]["slurm"]["time"]
    assert job["slurm"]["estimate"] == _capsule(finished)["job"]["slurm"]["estimate"]


def test_a_new_run_id_skips_one_whose_plan_files_are_left_without_a_script(
    finished: Path,
) -> None:
    out = finished / "predictions"
    (out / ".slurm" / "r1-rerun-1.job.json").write_text("{}", encoding="utf-8")

    _rerun(finished)

    assert (out / ".slurm" / "r1-rerun-2.sbatch").is_file()
    assert not (out / ".slurm" / "r1-rerun-1.sbatch").exists()
    assert (out / ".slurm" / "r1-rerun-1.job.json").read_text(encoding="utf-8") == "{}"


def test_an_empty_run_id_is_refused_not_replaced_by_a_new_one(
    finished: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    message = _refused(finished, capsys, "--run-id", "")
    assert "run id" in message.lower()


def test_a_rerun_never_adds_force_and_writes_it_only_when_the_capsule_records_it(
    finished: Path,
) -> None:
    out = finished / "predictions"
    _rerun(finished)
    assert "--force" not in (out / ".slurm" / "r1-rerun-1.sbatch").read_text(encoding="utf-8")

    document = _capsule(finished)
    document["job"]["flags"]["force"] = True
    _rerun(finished, "--run-id", "forced", capsule=_write_capsule(finished, document))
    forced = (out / ".slurm" / "forced.sbatch").read_text(encoding="utf-8")
    assert " --force" in forced


# -- bindings --------------------------------------------------------------------------------------


def test_a_missing_binding_is_refused_and_every_missing_name_is_listed(
    finished: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    message = _refused(finished, capsys, **{"option-checkpoint": None, "logs": None})
    assert "never guesses" in message
    assert "option-checkpoint (a file, named ck.zip when planned)" in message
    assert "logs (a folder)" in message
    assert "Add --bind NAME=PATH for each." in message


def test_a_name_the_job_does_not_have_is_refused_with_the_names_it_has(
    finished: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    message = _refused(finished, capsys, raw=str(finished / "scenes"))
    assert "--bind raw: the capsule's job has no binding of that name" in message
    assert "manifest, scenes, out, python, logs, results, coperceive, option-checkpoint" in message


def test_a_path_of_the_wrong_kind_is_refused(
    finished: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    message = _refused(finished, capsys, scenes=str(finished / "weights" / "ck.zip"))
    assert "the job's scenes is a folder, and there is no folder there" in message
    message = _refused(finished, capsys, **{"option-checkpoint": "weights/ck.zip"})
    assert "Give an absolute path" in message


@pytest.mark.parametrize(
    ("values", "message"),
    [
        (["scenes"], "--bind expects NAME=PATH, got 'scenes'."),
        (["=/x"], "--bind expects NAME=PATH, got '=/x'."),
        (["scenes=/a", "scenes=/b"], "--bind scenes is given twice"),
    ],
)
def test_bind_values_are_name_equals_path_once_per_name(values: list[str], message: str) -> None:
    with pytest.raises(ReproError, match=message):
        parse_bindings(values)


def test_a_path_with_spaces_quotes_and_other_characters_is_bound_and_quoted(
    finished: Path,
) -> None:
    """A bound path reaches the script through the same quoting as ``model run --slurm``."""
    odd = finished / "res 'q' $x `b` -l \u00fc"
    _rerun(finished, "--run-id", "odd", paths={"results": str(odd)})
    script = finished / "predictions" / ".slurm" / "odd.sbatch"
    text = script.read_text(encoding="utf-8")
    quoted = shlex.quote(str(odd.resolve()))
    assert f'mkdir -p {quoted}/"$SLURM_JOB_ID"' in text.splitlines()
    assert not odd.exists()  # a folder the job writes is not made by the plan
    done = subprocess.run(["bash", "-n", str(script)], capture_output=True, check=False)
    assert done.returncode == 0, done.stderr


# -- fingerprints ---------------------------------------------------------------------------------


def test_a_changed_checkpoint_is_refused_naming_the_fields_unless_accepted(
    finished: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    changed = finished / "other" / "ck.zip"
    changed.parent.mkdir()
    changed.write_bytes(b"other bytes\n")
    message = _refused(finished, capsys, **{"option-checkpoint": str(changed)})
    assert "The bound files are not the ones the capsule records: " in message
    for field in (
        "job.bindings option-checkpoint sha256",
        "experiment.checkpoint.sha256",
        "experiment.checkpoint.md5",
        "experiment.checkpoint.size_bytes",
    ):
        assert field in message
    assert "Nothing was written." in message
    assert "--accept-changed option-checkpoint" in message

    _rerun(
        finished,
        "--accept-changed",
        "option-checkpoint",
        paths={"option-checkpoint": str(changed)},
    )
    printed = capsys.readouterr()
    assert "warning: experiment.checkpoint.md5 is " in printed.err
    assert "option-checkpoint was accepted as changed" in printed.err
    record_path = finished / "predictions" / ".slurm" / "r1-rerun-1.rerun.json"
    record = json.loads(record_path.read_text(encoding="utf-8"))
    fields = [change["field"] for change in record["accepted_changes"]]
    assert fields == [
        "job.bindings option-checkpoint sha256",
        "experiment.checkpoint.sha256",
        "experiment.checkpoint.md5",
        "experiment.checkpoint.size_bytes",
    ]
    md5 = record["accepted_changes"][2]
    assert md5["recorded"] == _capsule(finished)["experiment"]["checkpoint"]["md5"]
    assert md5["found"] != md5["recorded"]
    assert all(change["binding"] == "option-checkpoint" for change in record["accepted_changes"])


def test_a_changed_scenes_folder_is_refused_naming_the_listing(
    finished: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (finished / "scenes" / "coop" / "extra.json").write_text("{}\n", encoding="utf-8")
    message = _refused(finished, capsys)
    assert "job.bindings scenes sha256" in message
    assert "experiment.split.listing_sha256" in message
    assert "--accept-changed scenes" in message


def test_a_changed_manifest_is_refused_before_anything_is_planned(
    finished: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    copy = finished / "plugin" / CHECKPOINT_MANIFEST.name
    shutil.copytree(CHECKPOINT_MANIFEST.parent, copy.parent)
    copy.write_text(CHECKPOINT_MANIFEST.read_text(encoding="utf-8") + "# changed\n", "utf-8")
    message = _refused(finished, capsys, manifest=str(copy))
    assert "job.bindings manifest sha256" in message
    assert "experiment.model.manifest_sha256" in message
    assert "--accept-changed manifest" in message


def test_an_accept_changed_name_the_job_does_not_have_is_refused(
    finished: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    message = _refused(finished, capsys, "--accept-changed", "weights")
    assert "--accept-changed weights: the capsule's job has no binding of that name" in message
    assert "and evaluation for how the job scores the run" in message


def test_a_changed_coperceive_commit_is_refused_unless_accepted(
    finished: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = _capsule(finished)
    document["job"]["renderer"]["coperceive_commit"] = "a" * 40
    edited = _write_capsule(finished, document)
    message = _refused_capsule(finished, capsys, edited)
    assert f"job.renderer.coperceive_commit is {'a' * 40} in the capsule" in message
    assert "for what is bound to coperceive" in message
    assert "--accept-changed coperceive" in message

    _rerun(finished, "--accept-changed", "coperceive", capsule=edited)
    assert "coperceive was accepted as changed" in capsys.readouterr().err
    record = json.loads(
        (finished / "predictions" / ".slurm" / "r1-rerun-1.rerun.json").read_text("utf-8")
    )
    (change,) = record["accepted_changes"]
    assert change["binding"] == "coperceive"
    assert change["field"] == "job.renderer.coperceive_commit"
    assert change["recorded"] == "a" * 40


def test_a_rerun_with_another_coperceive_than_the_runs_says_so_and_records_it(
    finished: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The job was planned at the bound tree's commit, so nothing is refused; the tree was
    another one when the job ran."""
    document = _capsule(finished)
    document["job"]["renderer"]["coperceive_commit"] = None
    document["run"]["code"].update(coperceive_commit="a" * 40, coperceive_changed=False)
    edited = _write_capsule(finished, document)

    def record(number: int) -> dict[str, Any]:
        path = finished / "predictions" / ".slurm" / f"r1-rerun-{number}.rerun.json"
        return json.loads(path.read_text(encoding="utf-8"))

    def bound_to(commit: str) -> None:
        def tree_code(_root: Path) -> CodeState:
            return CodeState(commit, False)

        monkeypatch.setattr(rerun, "tree_code", tree_code)

    capsys.readouterr()
    bound_to("b" * 40)
    _rerun(finished, capsule=edited)
    (note,) = record(1)["notes"]
    assert f"at commit {'a' * 40}" in note and f"is at commit {'b' * 40}" in note
    assert f"note: {note}\n" in capsys.readouterr().err
    assert record(1)["accepted_changes"] == []
    bound_to("a" * 40)
    _rerun(finished, capsule=edited)
    assert capsys.readouterr().err == ""
    assert "notes" not in record(2)


def test_a_changed_sample_count_is_refused_naming_it(
    finished: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = _capsule(finished)
    document["job"]["slurm"]["estimate"]["samples"] += 1
    message = _refused_capsule(finished, capsys, _write_capsule(finished, document))
    assert "job.slurm.estimate.samples is " in message
    assert "--accept-changed scenes" in message


@pytest.mark.parametrize(
    ("key", "value"),
    [("cpus", 1), ("mem_gb", 1), ("job_name", "model-other-r1")],
)
def test_a_header_value_the_manifest_now_gives_otherwise_is_refused_naming_it(
    finished: Path, capsys: pytest.CaptureFixture[str], key: str, value: object
) -> None:
    document = _capsule(finished)
    slurm = document["job"]["slurm"]
    slurm[key] = slurm[key] + value if isinstance(value, int) else value
    message = _refused_capsule(finished, capsys, _write_capsule(finished, document))
    assert f"job.slurm.{key} is " in message
    assert "for what is bound to manifest" in message
    assert "--accept-changed manifest" in message


def test_a_changed_dataset_file_is_refused_naming_it(
    finished: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = _capsule(finished)
    document["experiment"]["dataset"]["manifest_sha256"] = "0" * 64
    message = _refused_capsule(finished, capsys, _write_capsule(finished, document))
    recorded = f"experiment.dataset.manifest_sha256 is {'0' * 64} in the capsule"
    assert f"{recorded} and nothing for what is bound to scenes" in message
    assert "--accept-changed scenes" in message


def test_another_script_under_the_capsules_run_id_is_warned_about_and_recorded(
    finished: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    elsewhere = finished / "elsewhere"
    _rerun(finished, "--run-id", RUN, paths={"out": str(elsewhere)})
    printed = capsys.readouterr()
    assert "warning: the script is not the one the capsule records" in printed.err
    assert "the script is the one capsule" not in printed.out
    record = json.loads((elsewhere / ".slurm" / f"{RUN}.rerun.json").read_text("utf-8"))
    assert record["same_script"] is False
    assert record["run_id"] == RUN and record["rerun_of"] == RUN


def test_fingerprints_the_bound_files_cannot_answer_are_noted_and_recorded(
    finished: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = _capsule(finished)
    for binding in document["job"]["bindings"]:
        if binding["name"] == "coperceive":
            binding["sha256"] = "0" * 64
    document["job"]["flags"]["evaluate"] = False
    _rerun(finished, capsule=_write_capsule(finished, document))
    err = capsys.readouterr().err
    record = json.loads(
        (finished / "predictions" / ".slurm" / "r1-rerun-1.rerun.json").read_text("utf-8")
    )
    (folder, scoring) = record["unchecked"]
    assert folder.startswith("job.bindings coperceive: only the hash of the scenes and raw")
    assert scoring.startswith("experiment.eval: the job does not score the run")
    assert f"note: not checked: {folder}\n" in err
    assert f"note: not checked: {scoring}\n" in err
    assert record["accepted_changes"] == []


def test_the_models_code_and_config_the_capsule_records_are_noted_and_recorded(
    finished: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Nothing bound here answers them, so they are listed, never passed over in silence."""
    document = _capsule(finished)
    experiment = document["experiment"]
    experiment["model"]["code"] = {
        "forge": "github",
        "owner": "example-lab",
        "name": "example-model",
        "commit": "b" * 40,
    }
    experiment["config"]["base_sha256"] = "1" * 64
    _rerun(finished, capsule=_write_capsule(finished, document))
    err = capsys.readouterr().err
    record = json.loads(
        (finished / "predictions" / ".slurm" / "r1-rerun-1.rerun.json").read_text("utf-8")
    )
    (code, config) = record["unchecked"]
    assert code.startswith("experiment.model.code: where the model's code came from")
    assert config == (
        "experiment.config: the model's base config is not compared with anything bound here"
    )
    assert f"note: not checked: {code}\n" in err
    assert f"note: not checked: {config}\n" in err


def test_a_binding_this_coperceive_does_not_know_is_refused(
    finished: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = _capsule(finished)
    document["job"]["bindings"].append(
        {
            "name": "mystery",
            "kind": "dir",
            "role": None,
            "relative": None,
            "file_name": None,
            "sha256": None,
        }
    )
    message = _refused_capsule(finished, capsys, _write_capsule(finished, document))
    assert "has a binding mystery that this coperceive does not know how to use" in message


def test_a_fault_spec_that_reads_back_as_another_is_refused(
    finished: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Not the canonical text (no seed): the job would not be given the same text."""
    document = _capsule(finished)
    document["job"]["perturbation"] = "pose_noise_xy=0.5"
    message = _refused_capsule(finished, capsys, _write_capsule(finished, document))
    assert "job.perturbation reads back as another fault spec in this coperceive" in message


def test_a_capsule_written_by_the_desktop_app_is_refused(
    finished: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = _capsule(finished)
    document["job"]["renderer"]["name"] = "app"
    message = _refused_capsule(finished, capsys, _write_capsule(finished, document))
    assert "written by the desktop app" in message
    assert "ADR 0021" in message


def test_a_tilde_in_a_bound_path_is_expanded_once_for_every_use(
    finished: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A shell leaves ``~`` in ``--bind NAME=~/x``; the checks and the script both get the
    expanded path, so the planned paths given this way give the capsule's script."""
    monkeypatch.setenv("HOME", str(finished))
    tilde = {"scenes": "~/scenes", "option-checkpoint": "~/weights/ck.zip", "results": "~/res"}
    _rerun(finished, "--run-id", RUN, paths=tilde)
    printed = capsys.readouterr()
    assert f"the script is the one capsule {_capsule(finished)['id']} records" in printed.out
    assert "~/" not in (finished / "predictions" / ".slurm" / f"{RUN}.sbatch").read_text("utf-8")


# -- the evaluation step --------------------------------------------------------------------------

PRESET = "griffin-25m-acceptance-iou-v1"


def test_a_preset_this_coperceive_does_not_know_is_refused_before_writing(
    finished: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = _capsule(finished)
    document["job"]["flags"]["eval_preset"] = "no-such-preset"
    message = _refused_capsule(finished, capsys, _write_capsule(finished, document))
    assert "cannot score the run with this coperceive, so nothing was written" in message
    assert "unknown evaluation preset 'no-such-preset'" in message


def test_a_preset_defined_otherwise_under_the_same_id_is_refused_unless_accepted(
    finished: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = _capsule(finished)
    document["job"]["flags"]["eval_preset"] = PRESET
    document["experiment"]["eval"]["preset"] = {"id": PRESET, "sha256": "0" * 64}
    edited = _write_capsule(finished, document)
    message = _refused_capsule(finished, capsys, edited)
    assert "experiment.eval.preset is " in message
    assert "for how the job scores the run" in message
    assert "this coperceive defines the preset of that id otherwise" in message
    assert "--accept-changed evaluation" in message

    _rerun(finished, "--accept-changed", "evaluation", capsule=edited)
    capsys.readouterr()
    slurm = finished / "predictions" / ".slurm"
    record = json.loads((slurm / "r1-rerun-1.rerun.json").read_text("utf-8"))
    preset = next(c for c in record["accepted_changes"] if c["field"] == "experiment.eval.preset")
    assert preset["binding"] == "evaluation"
    assert preset["found"] == get_preset(PRESET).reference
    assert f"--preset {PRESET}" in (slurm / "r1-rerun-1.sbatch").read_text("utf-8")


def test_a_job_spec_without_the_preset_its_scores_were_made_with_is_refused(
    finished: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A job spec written before job specs recorded the preset, of a job planned with one."""
    document = _capsule(finished)
    assert "eval_preset" not in document["job"]["flags"]
    document["experiment"]["eval"]["preset"] = get_preset(PRESET).reference
    message = _refused_capsule(finished, capsys, _write_capsule(finished, document))
    assert "experiment.eval.preset is " in message
    assert "job.flags.eval_preset is not recorded" in message
    assert "experiment.eval.config_sha256" not in message
    assert "--accept-changed evaluation" in message


def test_the_record_is_written_only_after_the_plan_files(
    finished: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(*_args: object) -> None:
        raise OSError("no space left on the device")

    monkeypatch.setattr("coperceive.repro.rerun.write_plan_files", full)
    message = _refused(finished, capsys)
    assert "The rerun could not write its files" in message
    assert not (finished / "predictions" / ".slurm" / "r1-rerun-1.rerun.json").exists()


# -- what is never done ---------------------------------------------------------------------------


def _fake_sbatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An ``sbatch`` on ``PATH`` that writes what it was given to a file."""
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    called = tmp_path / "sbatch-called"
    sbatch = fake_bin / "sbatch"
    sbatch.write_text(
        f"#!/bin/sh\necho \"$@\" > '{called}'\necho 'Submitted batch job 4242'\n",
        encoding="utf-8",
    )
    sbatch.chmod(sbatch.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}")
    return called


def test_nothing_is_submitted_without_submit_and_submit_uses_sbatch(
    finished: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    called = _fake_sbatch(finished, monkeypatch)
    _rerun(finished)
    assert not called.exists()
    assert not [line for line in capsys.readouterr().out.splitlines() if line.startswith("job ")]

    _rerun(finished, "--submit")
    script = finished / "predictions" / ".slurm" / "r1-rerun-2.sbatch"
    assert called.read_text(encoding="utf-8") == f"{script}\n"
    assert capsys.readouterr().out.endswith("job 4242\n")


def test_submitting_over_a_run_that_exists_is_refused_before_anything_is_written(
    finished: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    called = _fake_sbatch(finished, monkeypatch)
    message = _refused(finished, capsys, "--run-id", RUN, "--submit")
    assert f"A folder of run {RUN} already exists under the bound out folder" in message
    assert not called.exists()


def test_submitting_into_a_run_folder_without_run_json_is_refused_too(
    finished: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A job that has started copying, or a run folder left without its run.json."""
    called = _fake_sbatch(finished, monkeypatch)
    (finished / "predictions" / "started").mkdir()
    message = _refused(finished, capsys, "--run-id", "started", "--submit")
    assert "A folder of run started already exists under the bound out folder" in message
    assert not called.exists()
    assert not (finished / "predictions" / ".slurm" / "started.sbatch").exists()


def test_a_file_that_holds_another_plan_is_never_replaced(
    finished: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    taken = finished / "predictions" / ".slurm" / "taken.sbatch"
    taken.write_text("#!/bin/bash\necho another plan\n", encoding="utf-8")
    message = _refused(finished, capsys, "--run-id", "taken")
    assert f"{taken} already exists and holds something else" in message
    assert taken.read_text(encoding="utf-8") == "#!/bin/bash\necho another plan\n"


def test_a_capsule_without_a_job_or_a_version_1_card_is_refused(
    finished: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = _capsule(finished)
    document["job"] = None
    with pytest.raises(SystemExit):
        _rerun(finished, capsule=_write_capsule(finished, document))
    message = capsys.readouterr().err
    assert "records no job" in message
    assert "a run an earlier version of the desktop app submitted" in message

    card = finished / "card.json"
    _main_ok(
        [
            *("repro", "export", RUN, "--root", str(finished / "scenes")),
            *("--predictions", str(finished / "predictions"), "--out", str(card)),
        ]
    )
    with pytest.raises(SystemExit):
        _rerun(finished, capsule=card)
    assert "is not a capsule (repro card version 2)" in capsys.readouterr().err


def test_an_edited_capsule_is_refused_by_its_check(
    finished: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = _capsule(finished)
    document["job"]["flags"]["force"] = True  # without new ids
    edited = finished / "edited.json"
    edited.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(SystemExit):
        _rerun(finished, capsule=edited)
    assert "does not pass its check" in capsys.readouterr().err


def test_the_help_says_how_rerun_differs_from_export_rerun(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit):
        main(["repro", "rerun", "--help"])
    text = " ".join(capsys.readouterr().out.split())
    other = "coperceive export rerun is something else: it writes a file for the Rerun viewer"
    assert other in text
    assert "--submit" in text and "Without it nothing is submitted." in text


# -- plan_sbatch with a pinned time ---------------------------------------------------------------


def _pinned_plan(tmp_path: Path, pinned: PinnedTime, eval_preset: str | None = None) -> SlurmPlan:
    scenes = tmp_path / "scenes"
    write_scene(replace(cooperative_scene(), scene_id="coop"), scenes / "coop")
    out = tmp_path / "predictions"
    manifest = load_manifest(FAKE)
    return plan_sbatch(
        manifest,
        select_model(manifest, "default"),
        scenes_root=scenes,
        scenes={"coop": read_scene(scenes / "coop")},
        run_id="p1",
        out_root=out,
        options=RunOptions(evaluate=eval_preset is not None, eval_preset=eval_preset),
        python=Path(PYTHON),
        logs_dir=tmp_path / "logs",
        results_dir=tmp_path / "results",
        partition="test-partition",
        scratch_template=SCRATCH,
        pinned=pinned,
    )


def test_a_pinned_time_and_estimate_are_written_and_no_earlier_run_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    part = EstimatePart("default", "earlier-run", 12.0, 3.5, 0.25)

    def no_runs(*_args: object) -> None:
        raise AssertionError("a pinned plan read the runs under --out")

    monkeypatch.setattr("coperceive.models.slurm.estimate_from_runs", no_runs)
    plan = _pinned_plan(tmp_path, PinnedTime("1-02:03:04", 99, (part,)))
    lines = plan.script.splitlines()
    out = tmp_path / "predictions"
    assert lines[1] == (
        "# model-fake-p1: emitted by coperceive model run in Slurm mode; --time from "
        f"provenance.timings of the newest fake default run under {out}:"
    )
    assert lines[2] == (
        "#   12 s staging + 3.5 s conversion + 0.25 s/sample x 99 samples, rounded up to 10 "
        "min, doubled."
    )
    assert "#SBATCH --time=1-02:03:04" in lines
    assert plan.time == "1-02:03:04"
    assert plan.estimate_samples == 99 and plan.estimate_parts == (part,)
    job = _spec(plan)
    assert job["slurm"]["time"] == "1-02:03:04"
    assert job["slurm"]["estimate"] == {
        "samples": 99,
        "models": [
            {
                "model": "default",
                "source": "earlier-run",
                "staging_s": 12.0,
                "conversion_s": 3.5,
                "per_sample_s": 0.25,
            }
        ],
    }


@pytest.mark.parametrize(
    ("pinned", "message"),
    [
        (PinnedTime("2 hours", 1, (EstimatePart("default", "manifest", 0, 0, 1),)), "HH:MM:SS"),
        (PinnedTime("00:10:00", 1, (EstimatePart("other", "manifest", 0, 0, 1),)), "other"),
        (PinnedTime("00:10:00", 1, ()), "for the models none"),
        (PinnedTime("00:10:00", 1, (EstimatePart("default", "guess", 0, 0, 1),)), "guess"),
    ],
)
def test_a_pinned_time_that_cannot_be_written_as_planned_is_refused(
    tmp_path: Path, pinned: PinnedTime, message: str
) -> None:
    with pytest.raises(SlurmError, match=message):
        _pinned_plan(tmp_path, pinned)


def test_the_job_spec_records_an_evaluation_preset_only_when_one_was_given(
    tmp_path: Path,
) -> None:
    part = (EstimatePart("default", "manifest", 0, 0, 0.01),)
    with_preset = _pinned_plan(
        tmp_path / "a", PinnedTime("00:20:00", 7, part), "griffin-25m-acceptance-iou-v1"
    )
    flags = _spec(with_preset)["flags"]
    assert flags["eval_preset"] == "griffin-25m-acceptance-iou-v1"
    assert "--preset griffin-25m-acceptance-iou-v1" in with_preset.script
    without = _pinned_plan(tmp_path / "b", PinnedTime("00:20:00", 7, part))
    assert "eval_preset" not in _spec(without)["flags"]


def _spec(plan: SlurmPlan) -> dict[str, Any]:
    assert plan.job_spec is not None, plan.job_spec_note
    return json.loads(plan.job_spec)
