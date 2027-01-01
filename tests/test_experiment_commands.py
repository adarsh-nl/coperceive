# SPDX-License-Identifier: Apache-2.0
"""``coperceive experiment plan|submit|status|cancel|fetch``.

Every scheduler command here is a fake on ``PATH`` that records how it was called; no test
reaches a real scheduler. The experiments, scenes and runs are synthetic.
"""

from __future__ import annotations

import io
import json
import os
import re
import shlex
import shutil
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from coperceive.cli import main
from coperceive.evaluation.config import load_config
from coperceive.evaluation.predictions import read_run_meta
from coperceive.evaluation.presets import get_preset
from coperceive.evaluation.scoring import config_sha256
from coperceive.hpc.scheduler import JobState, SchedulerError, SlurmAdapter
from coperceive.models.batch import RunOptions, run_batch
from coperceive.models.experiment_commands import (
    ExperimentError,
    confirmed,
    copy_small_files,
    load_experiment,
    model_run_argv,
    scheduler_command,
)
from coperceive.models.protocol import PROTOCOL, Configured, ProtocolError, decode, encode
from coperceive.models.spec import load_manifest
from coperceive.repro.capsule import experiment_id, scene_ids_sha256
from coperceive.repro.experiment import Experiment, RunRecord
from coperceive.store import write_scene

from tests.cooperative import cooperative_scene
from tests.fake_model_plugin import MANIFEST as FAKE
from tests.fault_boundary import fake_manifest
from tests.test_repro_capsule import capsule

FAKE_CHECKPOINT = FAKE.with_name("model-checkpoint.yaml")
SCRATCH = "/scratch/$USER/$SLURM_JOB_ID"
# One value with everything a shell or a command line treats specially.
AWKWARD = "sp ace 'q' \"d\" $HOME `id` -x é"
JOB_ID = "4242"
PRESET = get_preset("coperceive-default-v1")
PRESET_REF = {"id": PRESET.id, "sha256": PRESET.sha256}


@dataclass(frozen=True)
class Site:
    root: Path
    scenes: Path
    out: Path
    logs: Path
    results: Path
    bin: Path


def _executable(path: Path, text: str) -> None:
    """Write a fake command in one rename, so no process ever runs a half-written file."""
    partial = path.with_name(path.name + ".partial")
    partial.write_text(text, encoding="utf-8")
    partial.chmod(0o755)
    os.replace(partial, path)


@pytest.fixture
def site(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Site:
    for name in (
        "COPERCEIVE_SLURM_PARTITION",
        "COPERCEIVE_SLURM_GRES",
        "COPERCEIVE_SLURM_CONSTRAINT",
        "COPERCEIVE_SLURM_SCRATCH_TEMPLATE",
    ):
        monkeypatch.delenv(name, raising=False)
    scenes = tmp_path / "scenes"
    write_scene(replace(cooperative_scene(), scene_id="coop"), scenes / "coop")
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    calls = shlex.quote(str(tmp_path / "calls.txt"))
    # Each fake appends one line per call: its name and its arguments, each ended by \x1f.
    record = f'printf "%s\\037" "$(basename "$0")" "$@" >> {calls}; printf "\\n" >> {calls}\n'
    _executable(fake_bin / "sbatch", f"#!/bin/bash\n{record}echo 'Submitted batch job {JOB_ID}'\n")
    _executable(
        fake_bin / "squeue",
        f'#!/bin/bash\n{record}[ -z "$FAKE_SQUEUE_FAIL" ] || exit 1\nprintf "%s" "$FAKE_SQUEUE"\n',
    )
    _executable(fake_bin / "sacct", f'#!/bin/bash\n{record}printf "%s" "$FAKE_SACCT"\n')
    denied = '[ -z "$FAKE_SCANCEL_FAIL" ] || { echo "access denied" >&2; exit 1; }\n'
    _executable(fake_bin / "scancel", f"#!/bin/bash\n{record}{denied}")
    monkeypatch.setenv("PATH", f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setenv("FAKE_SQUEUE", "")
    monkeypatch.setenv("FAKE_SACCT", "")
    monkeypatch.delenv("FAKE_SQUEUE_FAIL", raising=False)
    monkeypatch.delenv("FAKE_SCANCEL_FAIL", raising=False)
    out, logs, results = tmp_path / "out", tmp_path / "logs", tmp_path / "results"
    return Site(tmp_path, scenes, out, logs, results, fake_bin)


def _calls(site: Site) -> list[list[str]]:
    path = site.root / "calls.txt"
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    return [line.removesuffix("\x1f").split("\x1f") for line in lines]


def _experiment(**blocks: Mapping[str, object] | None) -> dict[str, object]:
    """A synthetic experiment of the fake plugin on the one scene; ``blocks`` replaces keys
    of a block (``eval={"protocol": "legacy"}``) or the fault."""
    body: dict[str, Any] = {
        "dataset": {"id": None, "version": None, "manifest_sha256": None, "adapter": None},
        "split": {
            "name": "test",
            "scene_count": 1,
            "scene_ids": ["coop"],
            "scene_ids_sha256": scene_ids_sha256(["coop"]),
            "listing_sha256": None,
        },
        "model": {
            "plugin": "fake",
            "plugin_version": "0.0.1",
            "key": "default",
            "manifest_sha256": None,
            "code": None,
        },
        "checkpoint": {"file_name": None, "sha256": None, "md5": None, "size_bytes": None},
        "config": {"base_sha256": None, "overrides": []},
        "eval": {"preset": None, "protocol": None, "config_sha256": None},
        "fault": None,
        "seeds": {"fault": None, "model": None},
    }
    for name, value in blocks.items():
        if name == "fault":
            body["fault"] = value
        else:
            body[name] = {**body[name], **cast(Mapping[str, object], value)}
    return {**body, "id": experiment_id(body)}


def _write(site: Site, experiment: Mapping[str, object], name: str = "experiment.json") -> Path:
    path = site.root / name
    path.write_text(json.dumps(experiment), encoding="utf-8")
    return path


def _plan_argv(
    site: Site,
    path: Path,
    *extra: str,
    command: str = "plan",
    manifest: Path = FAKE,
    binds: Sequence[str] = (),
) -> list[str]:
    return [
        "experiment",
        command,
        str(path),
        f"--bind=manifest={manifest}",
        f"--bind=scenes={site.scenes}",
        f"--bind=out={site.out}",
        f"--bind=logs={site.logs}",
        f"--bind=results={site.results}",
        *[f"--bind={item}" for item in binds],
        "--run-id=r1",
        "--slurm-partition=test-partition",
        f"--slurm-scratch-template={SCRATCH}",
        *extra,
    ]


def _model_run_argv(site: Site, *extra: str, manifest: Path = FAKE) -> list[str]:
    """The ``model run --slurm`` command line a person would type for the same job."""
    return [
        "model",
        "run",
        "--manifest",
        str(manifest),
        # As one word, as a person types a folder that starts with '-'.
        f"--scenes={site.scenes}",
        f"--out={site.out}",
        "--run-id",
        "r1",
        "--model",
        "default",
        "--scene-ids",
        "coop",
        "--evaluate",
        "--slurm",
        f"--slurm-logs={site.logs}",
        f"--slurm-results={site.results}",
        "--slurm-partition",
        "test-partition",
        "--slurm-scratch-template",
        SCRATCH,
        *extra,
    ]


def _files(site: Site) -> dict[str, bytes]:
    folder = site.out / ".slurm"
    files = {path.name: path.read_bytes() for path in sorted(folder.iterdir())}
    shutil.rmtree(folder)
    return files


def _equal_to_model_run(
    site: Site,
    capsys: pytest.CaptureFixture[str],
    experiment_argv: list[str],
    model_argv: list[str],
) -> str:
    main(experiment_argv)
    planned = capsys.readouterr().out
    from_experiment = _files(site)
    main(model_argv)
    typed = capsys.readouterr().out
    from_model_run = _files(site)
    assert from_experiment == from_model_run
    assert set(from_experiment) == {"r1.sbatch", "r1.job.json", "r1.scenes.txt"}
    # The same lines, the script included, after what the experiment adds in front.
    assert planned.endswith(typed)
    return planned


# -- plan: the same job as model run --slurm -------------------------------------------------


CASES: dict[str, tuple[dict[str, Any], list[str], list[str], list[str]]] = {
    # name: (experiment blocks, experiment plan extra args, binds, model run extra args)
    "plain": ({}, [], [], []),
    "legacy_protocol": ({"eval": {"protocol": "legacy"}}, [], [], ["--protocol", "legacy"]),
    "fault_spec": (
        {"fault": {"seed": 7, "pose_noise_xy": 0.2}, "seeds": {"fault": 7}},
        [],
        [],
        ["--perturb", "pose_noise_xy=0.2,seed=7"],
    ),
    "own_gpu_request_and_node_features": (
        {},
        ["--slurm-gres=gpu:typea:1", "--slurm-constraint=feata|featb"],
        [],
        ["--slurm-gres", "gpu:typea:1", "--slurm-constraint", "feata|featb"],
    ),
    "a_model_option": ({}, ["--option=extra=true"], [], ["--option", "extra=true"]),
    "evaluation_preset": ({"eval": {"preset": PRESET_REF}}, [], [], ["--eval-preset", PRESET.id]),
    "evaluation_preset_and_own_gpu_request": (
        {"eval": {"preset": PRESET_REF}},
        ["--slurm-gres=gpu:typea:1", "--slurm-constraint=feata|featb"],
        [],
        [
            *("--eval-preset", PRESET.id),
            *("--slurm-gres", "gpu:typea:1", "--slurm-constraint", "feata|featb"),
        ],
    ),
}


@pytest.mark.parametrize("case", sorted(CASES))
def test_plan_writes_the_same_job_as_model_run(
    site: Site, capsys: pytest.CaptureFixture[str], case: str
) -> None:
    blocks, extra, binds, model_extra = CASES[case]
    path = _write(site, _experiment(**blocks))
    printed = _equal_to_model_run(
        site,
        capsys,
        _plan_argv(site, path, *extra, binds=binds),
        _model_run_argv(site, *model_extra),
    )
    assert printed.startswith(f"experiment {_experiment(**blocks)['id']}\n")
    assert not (site.out / "r1").exists()  # nothing ran
    assert _calls(site) == []  # nothing was submitted or asked


def test_plan_with_an_evaluation_config_and_its_hash(
    site: Site, capsys: pytest.CaptureFixture[str]
) -> None:
    config = site.root / "eval config.yaml"
    config.write_text("protocol: legacy\n", encoding="utf-8")
    digest = config_sha256(load_config(config, "legacy"))
    path = _write(site, _experiment(eval={"protocol": "legacy", "config_sha256": digest}))
    _equal_to_model_run(
        site,
        capsys,
        _plan_argv(site, path, binds=[f"eval_config={config}"]),
        _model_run_argv(site, "--protocol", "legacy", "--eval-config", str(config)),
    )


def test_plan_with_a_bound_checkpoint(site: Site, capsys: pytest.CaptureFixture[str]) -> None:
    checkpoint = site.root / "weights" / "net.pth"
    checkpoint.parent.mkdir()
    checkpoint.write_bytes(b"synthetic weights")
    path = _write(site, _experiment(checkpoint={"file_name": "net.pth", "size_bytes": 17}))
    _equal_to_model_run(
        site,
        capsys,
        _plan_argv(site, path, manifest=FAKE_CHECKPOINT, binds=[f"option-checkpoint={checkpoint}"]),
        _model_run_argv(site, "--option", f"checkpoint={checkpoint}", manifest=FAKE_CHECKPOINT),
    )


def test_the_printed_command_line_is_the_same_job(
    site: Site, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _write(site, _experiment(fault={"seed": 3, "latency_frames": 1}, seeds={"fault": 3}))
    main(_plan_argv(site, path, "--slurm-gres=gpu:2"))
    printed = capsys.readouterr().out
    planned = _files(site)
    line = next(text for text in printed.splitlines() if text.startswith("same job as: "))
    argv = shlex.split(line.removeprefix("same job as: coperceive "))
    main(argv)
    capsys.readouterr()
    assert _files(site) == planned


def test_awkward_paths_and_values_reach_the_script_unchanged(
    site: Site, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Spaces, quotes, $, backticks, a leading '-' and non-ASCII in every path and option
    value a user gives: the experiment's job is model run's, byte for byte, and valid shell."""
    awkward = site.root / AWKWARD
    awkward.mkdir()
    plugin = awkward / "plugin"
    plugin.mkdir()
    payload = cast(dict[str, Any], yaml.safe_load(FAKE_CHECKPOINT.read_text(encoding="utf-8")))
    payload["models"]["default"]["options"]["note"] = {
        "type": "str",
        "default": "",
        "description": "free text",
    }
    manifest = plugin / "model.yaml"
    manifest.write_text(yaml.safe_dump(payload), encoding="utf-8")
    shutil.copy(FAKE.with_name("worker.py"), plugin / "worker.py")
    shutil.copytree(site.scenes, awkward / "-scenes")
    checkpoint = awkward / "-weights" / "net.pth"
    checkpoint.parent.mkdir()
    checkpoint.write_bytes(b"synthetic weights")
    monkeypatch.chdir(awkward)
    path = _write(site, _experiment(checkpoint={"file_name": "net.pth"}))
    site = replace(site, scenes=Path("-scenes"), out=Path("-out"))
    note = f"note={AWKWARD}"
    binds = [f"option-checkpoint={checkpoint}"]
    _equal_to_model_run(
        site,
        capsys,
        _plan_argv(site, path, f"--option={note}", manifest=manifest, binds=binds),
        _model_run_argv(
            site, f"--option=checkpoint={checkpoint}", "--option", note, manifest=manifest
        ),
    )
    main(_plan_argv(site, path, f"--option={note}", manifest=manifest, binds=binds))
    capsys.readouterr()
    script = (site.out / ".slurm" / "r1.sbatch").read_text(encoding="utf-8")
    subprocess.run(["bash", "-n"], input=script, text=True, check=True)
    run_line = next(text for text in script.splitlines() if " -m coperceive model run " in text)
    assert note in shlex.split(run_line)
    assert str((awkward / "-scenes").resolve()) + "/" in shlex.split(
        next(text for text in script.splitlines() if "--files-from" in text)
    )
    target = '"$SCRATCH/checkpoints/checkpoint/"'
    staging = next(text for text in script.splitlines() if text.endswith(f" {target}"))
    assert shlex.split(staging)[:3] == ["rsync", "-a", str(checkpoint.resolve())]


def test_path_options_come_first_in_one_fixed_order_whatever_the_binding_order(
    tmp_path: Path,
) -> None:
    """The checkpoint, then ckpt_root, then the other path options by name, then the other
    options in the order given: the order the desktop app's plan writes them in, so the
    two jobs agree however the options were bound."""
    path = tmp_path / "experiment.json"
    path.write_text(json.dumps(_experiment()), encoding="utf-8")
    bindings = {
        "scenes": tmp_path / "scenes",
        "out": tmp_path / "out",
        "option-zeta": tmp_path / "z",
        "option-ckpt_root": tmp_path / "ckpts",
        "option-alpha": tmp_path / "a",
        "option-checkpoint": tmp_path / "net.pth",
    }
    argv = model_run_argv(load_experiment(path), bindings, run_id="r1", options=["b=1", "a=2"])
    options = [word.removeprefix("--option=") for word in argv if word.startswith("--option=")]
    assert options == [
        f"checkpoint={tmp_path / 'net.pth'}",
        f"ckpt_root={tmp_path / 'ckpts'}",
        f"alpha={tmp_path / 'a'}",
        f"zeta={tmp_path / 'z'}",
        "b=1",
        "a=2",
    ]


# name: (binding, or None for a Slurm flag; what to make there; model run flag; outcome).
# Each path is '-<name>' in a folder named AWKWARD (or AWKWARD without its spaces), given
# relative to that folder so it starts with '-', except where model run wants a full path
# (plugin_python) and for python_full_path, whose folder's characters reach the script.
BINDING_CASES: dict[str, tuple[str | None, str, str, str]] = {
    "logs": ("logs", "folder", "--slurm-logs", "refused"),  # #SBATCH lines hold no space
    "logs_without_a_space": ("logs", "folder", "--slurm-logs", "same job"),
    "results": ("results", "folder", "--slurm-results", "same job"),
    "python": ("python", "program", "--slurm-python", "same job"),
    "python_full_path": ("python", "program", "--slurm-python", "same job"),
    "plugin_python": ("plugin_python", "program", "--plugin-python", "same job"),
    "raw": ("raw", "folder", "--raw-root", "same job"),
    "media": ("media-1", "folder", "--media-root", "same job"),
    "artifacts": ("artifacts", "folder", "--artifacts", "same job"),
    "eval_config": ("eval_config", "config", "--eval-config", "same job"),
    "partition": (None, "", "--slurm-partition", "refused"),
    "partition_with_a_leading_dash": (None, "", "--slurm-partition", "same job"),
    "scratch_template": (None, "", "--slurm-scratch-template", "refused"),
    "gres": (None, "", "--slurm-gres", "refused"),
    "constraint": (None, "", "--slurm-constraint", "refused"),
}
SLURM_VALUES = {
    "partition": AWKWARD,
    "partition_with_a_leading_dash": "-p1",
    "scratch_template": f"/{AWKWARD}/$SLURM_JOB_ID",
    "gres": f"gpu:{AWKWARD}:1",
    "constraint": AWKWARD,
}


def _outcome(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
    """The exit code and the standard error of one command."""
    try:
        main(argv)
    except SystemExit as stopped:
        return int(stopped.code or 0), capsys.readouterr().err
    return 0, capsys.readouterr().err


@pytest.mark.parametrize("case", sorted(BINDING_CASES))
def test_every_binding_and_slurm_value_reaches_the_job_as_model_run_writes_it(
    site: Site, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """Each binding and Slurm value with spaces, quotes, $, backticks, a leading '-' and
    non-ASCII: the same job as model run's, byte for byte, or the same refusal."""
    binding, kind, flag, expected = BINDING_CASES[case]
    folder = site.root / (AWKWARD.replace(" ", "") if case.endswith("without_a_space") else AWKWARD)
    folder.mkdir()
    monkeypatch.chdir(folder)
    path = folder / f"-{case}"
    blocks: dict[str, Any] = {}
    if kind == "folder":
        path.mkdir()
    elif kind == "program":
        _executable(path, "#!/bin/sh\nexit 0\n")
    elif kind == "config":
        path.write_text("protocol: legacy\n", encoding="utf-8")
        blocks = {"eval": {"protocol": "legacy"}}
    extra: list[str] = []
    binds: list[str] = []
    model_extra = ["--protocol", "legacy"] if blocks else []
    if binding is None:
        value = SLURM_VALUES[case]
        extra.append(f"{flag}={value}")
        model_extra.append(f"{flag}={value}")
    elif binding in ("logs", "results"):  # replaces the folder both command lines name
        site = replace(site, **{binding: Path(path.name)})
    else:
        # model run wants a full plugin_python; a full python puts the folder in the script
        full = binding == "plugin_python" or case.endswith("full_path")
        value = str(path) if full else path.name
        binds.append(f"{binding}={value}")
        model_extra.append(f"{flag}={value}")
    experiment = _write(site, _experiment(**blocks))
    plan_argv = _plan_argv(site, experiment, *extra, binds=binds)
    model_argv = _model_run_argv(site, *model_extra)
    if expected == "same job":
        _equal_to_model_run(site, capsys, plan_argv, model_argv)
        return
    code, error = _outcome(plan_argv, capsys)
    typed_code, typed_error = _outcome(model_argv, capsys)
    assert code == typed_code == 1
    assert error == typed_error and error.strip()
    assert not (site.out / ".slurm").exists()


# -- plan: what is refused -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("blocks", "message"),
    [
        ({"eval": {"preset": {"id": "no-such-preset-v1", "sha256": "a" * 64}}}, "does not have"),
        ({"eval": {"preset": {**PRESET_REF, "sha256": "a" * 64}}}, f"has sha256 {PRESET.sha256}"),
        ({"config": {"overrides": [{"path": ["model", "x"], "value": 1}]}}, "overrides"),
        ({"split": {"scene_count": 2}}, "2 scenes"),
        ({"split": {"scene_ids_sha256": "b" * 64}}, "scene_ids_sha256"),
        ({"dataset": {"manifest_sha256": "c" * 64}}, "dataset.json"),
        ({"fault": {"seed": 4, "packet_loss": 0.1}}, "seeds.fault"),
        ({"model": {"plugin": "other"}}, "plugin fake"),
        ({"model": {"key": "missing-model"}}, "missing-model"),
        ({"checkpoint": {"file_name": "net.pth"}}, "takes none"),
        ({"eval": {"config_sha256": "d" * 64}}, "eval.config_sha256"),
        ({"split": {"scene_ids": []}}, "empty list"),
    ],
)
def test_an_experiment_the_job_cannot_honour_is_refused_before_anything_is_written(
    site: Site,
    capsys: pytest.CaptureFixture[str],
    blocks: dict[str, Any],
    message: str,
) -> None:
    path = _write(site, _experiment(**blocks))
    with pytest.raises(SystemExit) as stopped:
        main(_plan_argv(site, path))
    assert stopped.value.code == 1
    assert message in capsys.readouterr().err
    assert not (site.out / ".slurm").exists()


def test_facts_that_planning_does_not_check_are_noted_not_dropped(
    site: Site, capsys: pytest.CaptureFixture[str]
) -> None:
    code = {"forge": "github", "owner": "someone", "name": "net", "commit": "a" * 40}
    blocks: dict[str, Any] = {
        "config": {"base_sha256": "e" * 64},
        "model": {"code": code},
        "checkpoint": {"sha256": "f" * 64},
    }
    path = _write(site, _experiment(**blocks))
    printed = _equal_to_model_run(site, capsys, _plan_argv(site, path), _model_run_argv(site))
    notes = [line for line in printed.splitlines() if line.startswith("note: ")]
    assert len(notes) == 3
    assert notes[0].startswith("note: checkpoint.sha256 is not checked")
    assert notes[1].startswith("note: config.base_sha256 is not checked when a job is planned")
    assert notes[2].startswith("note: model.code is not checked when a job is planned")


def test_a_preset_and_a_protocol_that_disagree_are_refused_as_model_run_refuses_them(
    site: Site, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _write(site, _experiment(eval={"preset": PRESET_REF, "protocol": "legacy"}))
    code, error = _outcome(_plan_argv(site, path), capsys)
    model_argv = _model_run_argv(site, "--protocol", "legacy", "--eval-preset", PRESET.id)
    typed_code, typed_error = _outcome(model_argv, capsys)
    assert code == typed_code == 1
    assert error == typed_error and PRESET.id in error
    assert not (site.out / ".slurm").exists()


def test_a_fault_the_model_cannot_receive_is_refused_as_model_run_refuses_it(
    site: Site, capsys: pytest.CaptureFixture[str]
) -> None:
    """A model that reads nothing from its frames: the same refusal as model run's, nothing
    written; a manifest that does not say gets model run's warning and the same job."""
    raw = fake_manifest(site.root, {"frame_inputs": []})
    path = _write(site, _experiment(fault={"seed": 3, "latency_frames": 1}, seeds={"fault": 3}))
    code, error = _outcome(_plan_argv(site, path, manifest=raw), capsys)
    assert not (site.out / ".slurm").exists()
    model_argv = _model_run_argv(site, "--perturb", "latency_frames=1,seed=3", manifest=raw)
    typed_code, typed_error = _outcome(model_argv, capsys)
    assert code == typed_code == 1
    assert error == typed_error and "inputs.frame_inputs is empty" in error
    assert not (site.out / ".slurm").exists()

    main(_plan_argv(site, path))
    warned = capsys.readouterr().err
    from_experiment = _files(site)
    main(_model_run_argv(site, "--perturb", "latency_frames=1,seed=3"))
    assert capsys.readouterr().err == warned and "Add inputs.frame_inputs" in warned
    assert _files(site) == from_experiment


def test_a_bound_checkpoint_that_is_not_the_experiments_is_refused(
    site: Site, capsys: pytest.CaptureFixture[str]
) -> None:
    checkpoint = site.root / "other.pth"
    checkpoint.write_bytes(b"x")
    for blocks, message in (
        ({"file_name": "net.pth"}, "other.pth, the experiment names net.pth"),
        ({"file_name": "other.pth", "size_bytes": 2}, "has 1 bytes"),
    ):
        path = _write(site, _experiment(checkpoint=blocks))
        with pytest.raises(SystemExit):
            main(
                _plan_argv(
                    site, path, manifest=FAKE_CHECKPOINT, binds=[f"option-checkpoint={checkpoint}"]
                )
            )
        assert message in capsys.readouterr().err


@pytest.mark.parametrize(
    ("argv_change", "message"),
    [
        (["--bind=coperceive=/x"], "cannot be set"),
        (["--bind=elsewhere=/x"], "not a binding name"),
        (["--bind=scenes=/x"], "given twice"),
        (["--bind=media-2=/x"], "without a gap"),
        (["--bind=nothing"], "NAME=PATH"),
        (["--option=extra=true", "--option=extra=false"], "given twice"),
    ],
)
def test_bindings_and_options_are_checked(
    site: Site, capsys: pytest.CaptureFixture[str], argv_change: list[str], message: str
) -> None:
    path = _write(site, _experiment())
    with pytest.raises(SystemExit):
        main(_plan_argv(site, path, *argv_change))
    assert message in capsys.readouterr().err


def test_scenes_and_out_must_be_bound(site: Site, capsys: pytest.CaptureFixture[str]) -> None:
    path = _write(site, _experiment())
    with pytest.raises(SystemExit):
        main(["experiment", "plan", str(path), f"--bind=scenes={site.scenes}"])
    assert "--bind out=PATH" in capsys.readouterr().err


# -- the experiment file ---------------------------------------------------------------------


def test_an_experiment_without_an_id_gets_the_id_of_its_content(site: Site) -> None:
    document = _experiment()
    expected = document.pop("id")
    assert load_experiment(_write(site, document)).id == expected


def test_an_edited_experiment_or_one_the_format_refuses_is_refused(
    site: Site, capsys: pytest.CaptureFixture[str]
) -> None:
    edited = _experiment()
    edited["seeds"] = {"fault": None, "model": "changed after the id was computed"}
    with pytest.raises(SystemExit):
        main(_plan_argv(site, _write(site, edited)))
    assert "build the experiment again" in capsys.readouterr().err
    broken = _experiment()
    broken.pop("id")
    broken["split"] = {"name": "test"}
    broken["seeds"] = {"fault": None}
    with pytest.raises(SystemExit):
        main(_plan_argv(site, _write(site, broken)))
    error = capsys.readouterr().err
    # Every mistake in one run, each on its own line.
    assert "problems):" in error
    assert any(line.startswith("  $.split") for line in error.splitlines())
    assert any(line.startswith("  $.seeds") for line in error.splitlines())
    with_id = {**broken, "id": "exp-" + "1" * 12}  # also when the block carries an id
    with pytest.raises(SystemExit):
        main(_plan_argv(site, _write(site, with_id)))
    error = capsys.readouterr().err
    assert "$.split" in error and "$.seeds" in error
    (site.root / "bad.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(SystemExit):
        main(_plan_argv(site, site.root / "bad.json"))
    assert "not a JSON file" in capsys.readouterr().err


def test_a_capsule_gives_its_experiment_block(site: Site) -> None:
    card = capsule()
    path = _write(site, card)
    assert load_experiment(path) == Experiment.from_json(card["experiment"])


# -- submit ----------------------------------------------------------------------------------


class _Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


def test_submit_without_a_terminal_or_yes_submits_nothing(
    site: Site, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO("y\n"))
    path = _write(site, _experiment())
    with pytest.raises(SystemExit) as stopped:
        main(_plan_argv(site, path, command="submit"))
    assert stopped.value.code == 1
    assert "--yes" in capsys.readouterr().err
    assert _calls(site) == []
    assert not (site.out / ".slurm" / "r1.submission.json").exists()


@pytest.mark.parametrize("answer", ["\n", "n\n", "no\n", "", "yes please\n"])
def test_on_a_terminal_anything_but_yes_is_no(
    site: Site,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    answer: str,
) -> None:
    monkeypatch.setattr("sys.stdin", _Terminal(answer))
    path = _write(site, _experiment())
    with pytest.raises(SystemExit):
        main(_plan_argv(site, path, command="submit"))
    error = capsys.readouterr().err
    assert "Submit it? [y/N]" in error and "Nothing was submitted." in error
    assert _calls(site) == []


def test_a_yes_on_the_terminal_runs_exactly_the_command_it_showed(
    site: Site, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    awkward = site.root / AWKWARD
    awkward.mkdir()
    monkeypatch.chdir(awkward)
    monkeypatch.setattr("sys.stdin", _Terminal("y\n"))
    path = _write(site, _experiment())
    site = replace(site, out=Path("-out"))
    main(_plan_argv(site, path, command="submit"))
    captured = capsys.readouterr()
    shown = next(
        line.removeprefix("The job is submitted with: ")
        for line in captured.err.splitlines()
        if line.startswith("The job is submitted with: ")
    )
    script = (awkward / "-out" / ".slurm" / "r1.sbatch").resolve()
    assert shlex.split(shown) == ["sbatch", str(script)]
    assert _calls(site) == [["sbatch", str(script)]]
    assert f"job {JOB_ID}\n" in captured.out
    record = json.loads((script.parent / "r1.submission.json").read_text(encoding="utf-8"))
    assert record["job_id"] == JOB_ID and record["run_id"] == "r1"
    assert record["experiment"] == _experiment()
    assert "--force" not in script.read_text(encoding="utf-8")


def test_submit_always_starts_a_new_run(site: Site, capsys: pytest.CaptureFixture[str]) -> None:
    path = _write(site, _experiment())
    main(_plan_argv(site, path, "--yes", command="submit"))
    capsys.readouterr()
    script = (site.out / ".slurm" / "r1.sbatch").read_bytes()
    for extra in (["--yes"], []):  # submit, then plan: a submitted run is never planned over
        with pytest.raises(SystemExit):
            main(_plan_argv(site, path, *extra, command="submit" if extra else "plan"))
        assert "was submitted already" in capsys.readouterr().err
    assert (site.out / ".slurm" / "r1.sbatch").read_bytes() == script
    (site.out / "r2").mkdir()
    with pytest.raises(SystemExit):
        main([*_plan_argv(site, path, "--yes", command="submit"), "--run-id=r2"])
    assert "always starts a new run" in capsys.readouterr().err
    assert len(_calls(site)) == 1


def test_without_a_run_id_each_submit_gets_a_new_one(
    site: Site, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _write(site, _experiment())
    argv = _plan_argv(site, path, "--yes", command="submit")
    argv.remove("--run-id=r1")
    main(argv)
    capsys.readouterr()
    (record,) = (site.out / ".slurm").glob("*.submission.json")
    run_id = json.loads(record.read_text("utf-8"))["run_id"]
    assert run_id.startswith(f"{_experiment()['id']}-")
    assert record.name == f"{run_id}.submission.json"
    assert (site.out / ".slurm" / f"{run_id}.sbatch").is_file()


# -- status ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("squeue", "sacct", "fail", "expected"),
    [
        ("RUNNING\n", "", False, "is running (Slurm: RUNNING)"),
        ("PENDING\n", "", False, "is pending (Slurm: PENDING)"),
        ("CONFIGURING\n", "", False, "is pending (Slurm: CONFIGURING)"),
        ("COMPLETING\n", "", False, "is running (Slurm: COMPLETING)"),
        ("", "COMPLETED\n", False, "is completed (Slurm: COMPLETED)"),
        ("", "CANCELLED by 1000\n", False, "is cancelled (Slurm: CANCELLED)"),
        ("", "OUT_OF_MEMORY\n", False, "is failed (Slurm: OUT_OF_MEMORY)"),
        ("", "COMPLETED\n", True, "is completed (Slurm: COMPLETED)"),
        ("", "PREEMPTED\n", False, "is failed (Slurm: PREEMPTED)"),
        ("", "REVOKED\n", False, "is unknown (Slurm: REVOKED)"),
        ("", "", False, "is unknown (Slurm has no record of the job)"),
    ],
)
def test_status_reads_the_scheduler_and_never_guesses(
    site: Site,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    squeue: str,
    sacct: str,
    fail: bool,
    expected: str,
) -> None:
    main(_plan_argv(site, _write(site, _experiment()), "--yes", command="submit"))
    capsys.readouterr()
    monkeypatch.setenv("FAKE_SQUEUE", squeue)
    monkeypatch.setenv("FAKE_SACCT", sacct)
    if fail:
        monkeypatch.setenv("FAKE_SQUEUE_FAIL", "1")
    main(["experiment", "status", "r1", "--out", str(site.out)])
    assert capsys.readouterr().out == f"run r1: job {JOB_ID} {expected}\n"
    asked = [call[0] for call in _calls(site)[1:]]
    assert asked == (["squeue"] if squeue else ["squeue", "sacct"])


def test_the_slurm_states_map_as_the_apps_adapter_maps_them() -> None:
    """One mapping of Slurm's state words for the app and the CLI: every word of the app's
    ``map_slurm_state`` gives the same state here, and a word it does not list is unknown."""
    rust = Path(__file__).parents[1] / "src-tauri" / "src" / "slurm_adapter.rs"
    source = rust.read_text(encoding="utf-8")
    body = source[source.index("pub fn map_slurm_state") :]
    body = body[: body.index("\n}\n")]
    arms = re.findall(r'((?:"[a-z_]+"\s*\|?\s*)+)=>\s*JobState::(\w+)', body)
    words = [(word, state) for text, state in arms for word in re.findall(r'"([a-z_]+)"', text)]
    assert len(words) >= 19 and ("completing", "Running") in words

    def state_of(word: str) -> JobState:
        def runner(argv: list[str], stdin: str | None = None) -> str:
            return f"{word.upper()}\n"

        return SlurmAdapter(runner).job_state("7")[0]

    for word, state in words:
        assert state_of(word) is JobState[state.upper()], word
    assert state_of("revoked") is JobState.UNKNOWN


def test_status_of_a_run_that_was_never_submitted(
    site: Site, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit):
        main(["experiment", "status", "r1", "--out", str(site.out)])
    assert "No submission of run r1" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("key", "value"),
    [("run_id", "../elsewhere"), ("job_id", "12; rm"), ("experiment", {"split": None})],
)
def test_a_changed_submission_record_is_refused(
    site: Site, capsys: pytest.CaptureFixture[str], key: str, value: object
) -> None:
    main(_plan_argv(site, _write(site, _experiment()), "--yes", command="submit"))
    capsys.readouterr()
    path = site.out / ".slurm" / "r1.submission.json"
    record = json.loads(path.read_text("utf-8"))
    path.write_text(json.dumps({**record, key: value}), encoding="utf-8")
    with pytest.raises(SystemExit):
        main(["experiment", "fetch", "r1", "--out", str(site.out), "--to", str(site.root / "home")])
    assert "is not a submission record" in capsys.readouterr().err
    assert [call[0] for call in _calls(site)] == ["sbatch"]  # the scheduler was not asked


def test_the_adapter_reports_a_scheduler_that_cannot_answer() -> None:
    def runner(argv: list[str], stdin: str | None = None) -> str:
        raise SchedulerError(f"{argv[0]} failed")

    with pytest.raises(SchedulerError, match="sacct failed") as failed:
        SlurmAdapter(runner).job_state("7")
    # What to do when Slurm keeps no accounting: look at the run, then ask again later.
    assert "results folder" in str(failed.value) and "try again later" in str(failed.value)

    def answers(argv: list[str], stdin: str | None = None) -> str:
        return {"squeue": "", "sacct": "TIMEOUT\n"}[argv[0]]

    adapter = SlurmAdapter(answers)
    assert adapter.job_state("7") == (JobState.FAILED, "TIMEOUT")
    assert adapter.status("7") is JobState.FAILED


# -- cancel ----------------------------------------------------------------------------------


def _submitted(
    site: Site, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, squeue: str
) -> list[str]:
    """Submit run r1, whose job the queue then lists as ``squeue``; the words that cancel it."""
    main(_plan_argv(site, _write(site, _experiment()), "--yes", command="submit"))
    capsys.readouterr()
    monkeypatch.setenv("FAKE_SQUEUE", squeue)
    return ["experiment", "cancel", "r1", "--out", str(site.out)]


def _cancelled(site: Site) -> list[list[str]]:
    return [call for call in _calls(site) if call[0] == "scancel"]


@pytest.mark.parametrize(("word", "state"), [("PENDING", "pending"), ("RUNNING", "running")])
def test_a_yes_on_the_terminal_cancels_with_exactly_the_command_it_showed(
    site: Site,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    word: str,
    state: str,
) -> None:
    argv = _submitted(site, capsys, monkeypatch, f"{word}\n")
    monkeypatch.setattr("sys.stdin", _Terminal("y\n"))
    main(argv)
    captured = capsys.readouterr()
    shown = next(
        line.removeprefix("The job is cancelled with: ")
        for line in captured.err.splitlines()
        if line.startswith("The job is cancelled with: ")
    )
    assert shown == f"scancel {JOB_ID}"
    assert "Cancel it? [y/N]" in captured.err and "ubmit" not in captured.err
    assert _cancelled(site) == [shlex.split(shown)]
    # The state is read before the question, and the record stays for status and fetch.
    assert [call[0] for call in _calls(site)] == ["sbatch", "squeue", "scancel"]
    assert captured.out.startswith(f"job {JOB_ID} of run r1 is {state} (Slurm: {word})\n")
    assert f"asked Slurm to cancel job {JOB_ID} with: {shown}\n" in captured.out
    assert (site.out / ".slurm" / "r1.submission.json").is_file()


@pytest.mark.parametrize("answer", ["\n", "n\n", "no\n", "", "yes please\n"])
def test_anything_but_yes_cancels_nothing(
    site: Site,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    answer: str,
) -> None:
    argv = _submitted(site, capsys, monkeypatch, "RUNNING\n")
    monkeypatch.setattr("sys.stdin", _Terminal(answer))
    with pytest.raises(SystemExit) as stopped:
        main(argv)
    assert stopped.value.code == 1
    error = capsys.readouterr().err
    assert "Cancel it? [y/N]" in error and "Nothing was cancelled." in error
    assert _cancelled(site) == []


def test_cancel_without_a_terminal_needs_yes_and_then_runs_scancel_once(
    site: Site, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    argv = _submitted(site, capsys, monkeypatch, "RUNNING\n")
    monkeypatch.setattr("sys.stdin", io.StringIO("y\n"))
    with pytest.raises(SystemExit) as stopped:
        main(argv)
    assert stopped.value.code == 1
    error = capsys.readouterr().err
    assert "Nothing was cancelled" in error and "--yes" in error
    assert f"scancel {JOB_ID}" in error
    assert _cancelled(site) == []
    main([*argv, "--yes"])
    assert f"with: scancel {JOB_ID}\n" in capsys.readouterr().out
    assert _cancelled(site) == [["scancel", JOB_ID]]


@pytest.mark.parametrize(
    ("squeue", "sacct", "expected"),
    [
        ("", "COMPLETED\n", "is completed (Slurm: COMPLETED), so there is nothing to cancel"),
        ("", "TIMEOUT\n", "is failed (Slurm: TIMEOUT), so there is nothing to cancel"),
        ("", "CANCELLED by 1000\n", "is cancelled (Slurm: CANCELLED), so there is nothing"),
        ("", "", "is unknown (Slurm has no record of the job), and only a pending or running"),
        ("REVOKED\n", "", "is unknown (Slurm: REVOKED), and only a pending or running"),
    ],
)
def test_cancel_refuses_a_job_that_is_not_waiting_or_running(
    site: Site,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    squeue: str,
    sacct: str,
    expected: str,
) -> None:
    argv = _submitted(site, capsys, monkeypatch, squeue)
    monkeypatch.setenv("FAKE_SACCT", sacct)
    with pytest.raises(SystemExit) as stopped:
        main([*argv, "--yes"])
    assert stopped.value.code == 1
    error = capsys.readouterr().err
    assert f"Nothing was cancelled: job {JOB_ID} of run r1 {expected}" in error
    assert _cancelled(site) == []


def test_cancel_refuses_a_run_without_a_submission_of_its_own(
    site: Site, capsys: pytest.CaptureFixture[str]
) -> None:
    """A run nobody submitted here, a grid and a cell of it: Slurm is not even asked."""
    site.out.mkdir()
    (site.out / "g1.grid.json").write_text("{}", encoding="utf-8")
    for run_id, expected in (
        ("r1", "No submission of run r1"),
        ("g1", "Nothing was cancelled: g1 belongs to the grid g1"),
        ("g1-0123456789ab", "Nothing was cancelled: g1-0123456789ab belongs to the grid g1"),
    ):
        with pytest.raises(SystemExit) as stopped:
            main(["experiment", "cancel", run_id, "--out", str(site.out), "--yes"])
        assert stopped.value.code == 1
        assert expected in capsys.readouterr().err
    assert _calls(site) == []


def test_a_submission_still_asks_in_its_own_words(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """``confirmed`` asks for a submission unless its caller words it otherwise."""
    monkeypatch.setattr("sys.stdin", _Terminal("y\n"))
    assert confirmed("sbatch a", False)
    assert capsys.readouterr().err == "The job is submitted with: sbatch a\nSubmit it? [y/N] "
    monkeypatch.setattr("sys.stdin", io.StringIO("y\n"))
    with pytest.raises(ExperimentError) as refused:
        confirmed("sbatch a", False)
    assert str(refused.value) == (
        "Nothing was submitted. This command asks before it submits and this is not a "
        "terminal: read the job script above, then run the command again with --yes."
    )


def test_cancel_says_when_slurm_refuses_it(
    site: Site, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    argv = _submitted(site, capsys, monkeypatch, "RUNNING\n")
    monkeypatch.setenv("FAKE_SCANCEL_FAIL", "1")
    with pytest.raises(SystemExit) as stopped:
        main([*argv, "--yes"])
    assert stopped.value.code == 1
    captured = capsys.readouterr()
    assert f"did not confirm that job {JOB_ID} is cancelled" in captured.err
    assert "access denied" in captured.err and "experiment status r1" in captured.err
    assert "asked Slurm" not in captured.out
    assert _cancelled(site) == [["scancel", JOB_ID]]


def test_cancel_says_when_slurm_does_not_answer(
    site: Site, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    argv = _submitted(site, capsys, monkeypatch, "RUNNING\n")

    def slow(command: list[str], stdin: str | None = None) -> str:
        if command[0] == "scancel":
            raise SchedulerError("scancel did not answer within 60 s; try again later.")
        return scheduler_command(command, stdin)

    monkeypatch.setattr("coperceive.models.experiment_commands.scheduler_command", slow)
    with pytest.raises(SystemExit) as stopped:
        main([*argv, "--yes"])
    assert stopped.value.code == 1
    error = capsys.readouterr().err
    assert "within 60 s; try again later. Look at its state with" in error


# -- fetch -----------------------------------------------------------------------------------


def _finished_run(site: Site, capsys: pytest.CaptureFixture[str]) -> Path:
    """Submit, then put where the job script copies its run what a finished job leaves."""
    main(_plan_argv(site, _write(site, _experiment()), "--yes", command="submit"))
    home = site.results / JOB_ID
    main(
        [
            "model",
            "run",
            "--manifest",
            str(FAKE),
            "--scenes",
            str(site.scenes),
            "--out",
            str(home),
            "--run-id",
            "r1",
        ]
    )
    capsys.readouterr()
    run = home / "r1"
    (run / "environment.json").write_text('{"python": "3.12.0"}\n', encoding="utf-8")
    (run / "coop" / "points.bin").write_bytes(b"\0" * 16)
    (run / "linked.json").symlink_to(run / "run.json")
    return run


def test_fetch_refuses_a_run_that_has_not_ended(
    site: Site, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _finished_run(site, capsys)
    monkeypatch.setenv("FAKE_SQUEUE", "RUNNING\n")
    with pytest.raises(SystemExit):
        main(["experiment", "fetch", "r1", "--out", str(site.out), "--to", str(site.root / "home")])
    assert "is not finished: job 4242 is running" in capsys.readouterr().err
    assert not (site.root / "home").exists()


def test_fetch_copies_the_small_files_and_writes_a_run_record(
    site: Site, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _finished_run(site, capsys)
    monkeypatch.setenv("FAKE_SACCT", "COMPLETED\n")
    target = site.root / "home"
    main(["experiment", "fetch", "r1", "--out", str(site.out), "--to", str(target)])
    printed = capsys.readouterr().out
    fetched = target / "r1"
    assert (fetched / "run.json").read_bytes() == (run / "run.json").read_bytes()
    assert (fetched / "coop" / "boxes.parquet").is_file()
    assert (fetched / "environment.json").is_file()
    assert not (fetched / "coop" / "points.bin").exists()
    assert not (fetched / "linked.json").exists()
    assert "not copied: coop/points.bin (not a result file)" in printed
    assert "not copied: linked.json (a link)" in printed
    record = RunRecord.from_json(json.loads((fetched / "run-record.json").read_text("utf-8")))
    provenance = json.loads((run / "run.json").read_text("utf-8"))["provenance"]
    assert record.run_id == "r1" and record.status == "complete"
    assert record.scheduler.job_id == JOB_ID and record.scheduler.kind == "slurm"
    assert record.counts.frames_run == provenance["frames_run"]
    assert record.counts.boxes_written == provenance["boxes_written"]
    assert record.outputs.boxes is not None
    assert [digest.scene_id for digest in record.outputs.boxes] == ["coop"]
    assert record.loaded_model is None  # the fake plugin does not say what it loaded
    assert json.loads((fetched / "experiment.json").read_text("utf-8")) == _experiment()
    assert (fetched / "job.json").read_bytes() == (site.out / ".slurm" / "r1.job.json").read_bytes()
    with pytest.raises(SystemExit):  # never written over
        main(["experiment", "fetch", "r1", "--out", str(site.out), "--to", str(target)])
    assert "never writes over" in capsys.readouterr().err


def test_fetch_records_the_loaded_model_and_warns_when_it_is_not_the_keys(
    site: Site, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _finished_run(site, capsys)
    meta = json.loads((run / "run.json").read_text("utf-8"))
    meta["provenance"]["loaded_model"] = "other_net"
    (run / "run.json").write_text(json.dumps(meta), encoding="utf-8")
    submission = site.out / ".slurm" / "r1.submission.json"
    record = json.loads(submission.read_text("utf-8"))
    record["model_method"] = "fake_net"
    submission.write_text(json.dumps(record), encoding="utf-8")
    monkeypatch.setenv("FAKE_SACCT", "FAILED\n")  # a finished job that failed is fetched too
    main(["experiment", "fetch", "r1", "--out", str(site.out), "--to", str(site.root / "home")])
    error = capsys.readouterr().err
    assert "the run loaded model other_net, but its model key stands for fake_net" in error
    fetched = json.loads((site.root / "home" / "r1" / "run-record.json").read_text("utf-8"))
    assert fetched["loaded_model"] == "other_net"


def test_fetch_of_a_job_that_brought_nothing_home_names_its_log(
    site: Site, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    main(_plan_argv(site, _write(site, _experiment()), "--yes", command="submit"))
    capsys.readouterr()
    monkeypatch.setenv("FAKE_SACCT", "CANCELLED by 1000\n")
    with pytest.raises(SystemExit):
        main(["experiment", "fetch", "r1", "--out", str(site.out), "--to", str(site.root / "home")])
    error = capsys.readouterr().err
    assert "nothing came home" in error and f"model-fake-r1-{JOB_ID}.out" in error


def test_copy_small_files_leaves_out_large_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "run"
    source.mkdir()
    (source / "a.json").write_text("{}", encoding="utf-8")
    (source / "big.log").write_bytes(b"x" * 8)
    os.mkfifo(source / "pipe.json")  # copying a pipe would wait for a writer forever
    monkeypatch.setattr("coperceive.models.experiment_commands.FETCH_MAX_BYTES", 4)
    copied, skipped = copy_small_files(source, tmp_path / "copy")
    assert copied == 1
    assert skipped == [("big.log", "over 4 bytes"), ("pipe.json", "not a regular file")]
    assert (tmp_path / "copy" / "a.json").is_file() and not (tmp_path / "copy" / "big.log").exists()


@pytest.mark.parametrize("damage", ["no run.json", "no status", "a bad boxes file"])
def test_a_fetch_that_is_refused_writes_nothing(
    site: Site, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    run = _finished_run(site, capsys)
    if damage == "no run.json":
        (run / "run.json").unlink()
        (run / "linked.json").unlink()
        message = "left no run.json"
    elif damage == "no status":
        meta = json.loads((run / "run.json").read_text("utf-8"))
        del meta["provenance"]["status"]
        (run / "run.json").write_text(json.dumps(meta), encoding="utf-8")
        message = "records no run status"
    else:
        (run / "coop" / "boxes.parquet").write_bytes(b"not parquet")
        message = "is not a readable Parquet file"
    monkeypatch.setenv("FAKE_SACCT", "COMPLETED\n")
    target = site.root / "home"
    argv = ["experiment", "fetch", "r1", "--out", str(site.out), "--to", str(target)]
    with pytest.raises(SystemExit):
        main(argv)
    assert message in capsys.readouterr().err
    assert not target.exists()  # so the next fetch, after the cause is fixed, is not refused


def test_a_fetch_that_stops_while_writing_says_to_remove_the_folder(
    site: Site, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _finished_run(site, capsys)
    monkeypatch.setenv("FAKE_SACCT", "COMPLETED\n")

    def full(*args: object, **kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("coperceive.models.experiment_commands._write_json", full)
    target = site.root / "home"
    with pytest.raises(SystemExit):
        main(["experiment", "fetch", "r1", "--out", str(site.out), "--to", str(target)])
    error = capsys.readouterr().err
    assert f"fetch stopped while it wrote {target / 'r1'}" in error
    assert "remove it, then fetch again" in error


def test_status_and_fetch_expand_a_leading_tilde_as_the_bindings_do(
    site: Site, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _finished_run(site, capsys)
    monkeypatch.setenv("HOME", str(site.root))
    monkeypatch.setenv("FAKE_SACCT", "COMPLETED\n")
    main(["experiment", "status", "r1", "--out", f"~/{site.out.name}"])
    assert capsys.readouterr().out == f"run r1: job {JOB_ID} is completed (Slurm: COMPLETED)\n"
    main(["experiment", "fetch", "r1", "--out", f"~/{site.out.name}", "--to", "~/home"])
    capsys.readouterr()
    assert (site.root / "home" / "r1" / "run-record.json").is_file()


def test_fetch_warns_when_the_plugin_ran_code_at_another_commit(
    site: Site, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _finished_run(site, capsys)
    submission = site.out / ".slurm" / "r1.submission.json"
    record = json.loads(submission.read_text("utf-8"))
    code = {"forge": "github", "owner": "someone", "name": "net", "commit": "a" * 40}
    record["experiment"]["model"]["code"] = code
    submission.write_text(json.dumps(record), encoding="utf-8")
    meta = json.loads((run / "run.json").read_text("utf-8"))
    monkeypatch.setenv("FAKE_SACCT", "COMPLETED\n")
    for reported, warned in (("aaaaaaaa", False), ("b" * 40, True)):
        meta["provenance"]["git_commit"] = reported
        (run / "run.json").write_text(json.dumps(meta), encoding="utf-8")
        target = site.root / f"home-{reported[:1]}"
        main(["experiment", "fetch", "r1", "--out", str(site.out), "--to", str(target)])
        error = capsys.readouterr().err
        expected = f"the plugin reported code at commit {reported}, the experiment names model"
        assert (expected in error) is warned


_WANTED = "a" * 40
_ABSENT = object()  # provenance without the key, as from a plugin that does not report it


@pytest.mark.parametrize(
    ("code_commit", "git_commit", "expected"),
    [
        pytest.param(_WANTED, "bbbbbbbb", None, id="same-commit-wins-over-git-commit"),
        pytest.param(
            "c" * 40,
            "aaaaaaaa",
            f"the run imported model code at commit {'c' * 40}, the experiment names model "
            f"code at commit {_WANTED}",
            id="another-commit",
        ),
        pytest.param(
            None,
            "aaaaaaaa",
            "the run imported the model code installed in its environment, not the "
            f"experiment's model code at commit {_WANTED} (the run named no code folder)",
            id="environment-package",
        ),
        pytest.param(
            _ABSENT,
            "b" * 40,
            f"the plugin reported code at commit {'b' * 40}, the experiment names model code "
            f"at commit {_WANTED}",
            id="absent-falls-back-to-git-commit",
        ),
        pytest.param(_ABSENT, "aaaaaaaa", None, id="absent-and-a-matching-short-git-commit"),
    ],
)
def test_fetch_compares_the_imported_commit_in_full_before_the_plugins_commit(
    site: Site,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    code_commit: object,
    git_commit: str,
    expected: str | None,
) -> None:
    """``provenance.code_commit`` (the commit the run imported) is compared in full and,
    when present, decides alone; ``git_commit`` is the fallback for runs without it."""
    run = _finished_run(site, capsys)
    submission = site.out / ".slurm" / "r1.submission.json"
    record = json.loads(submission.read_text("utf-8"))
    code = {"forge": "github", "owner": "someone", "name": "net", "commit": _WANTED}
    record["experiment"]["model"]["code"] = code
    submission.write_text(json.dumps(record), encoding="utf-8")
    meta = json.loads((run / "run.json").read_text("utf-8"))
    meta["provenance"]["git_commit"] = git_commit
    meta["provenance"].pop("code_commit", None)
    if code_commit is not _ABSENT:
        meta["provenance"]["code_commit"] = code_commit
    (run / "run.json").write_text(json.dumps(meta), encoding="utf-8")
    monkeypatch.setenv("FAKE_SACCT", "COMPLETED\n")
    main(["experiment", "fetch", "r1", "--out", str(site.out), "--to", str(site.root / "home")])
    error = capsys.readouterr().err
    found = error.count("the run imported") + error.count("the plugin reported code")
    if expected is None:
        assert found == 0, error
    else:
        assert found == 1 and expected in error, error


# -- what the plugin says it loaded ------------------------------------------------------------


def test_configured_carries_the_loaded_model() -> None:
    message = Configured(scene_id="coop", loaded_model="net_a")
    assert json.loads(encode(message))["loaded_model"] == "net_a"
    assert decode(encode(message)) == message
    assert b"loaded_model" not in encode(Configured(scene_id="coop"))
    line = {"type": "configured", "protocol": PROTOCOL, "scene_id": "coop", "loaded_model": None}
    # null: the child does not know; read as an absent key is.
    assert decode((json.dumps(line) + "\n").encode("utf-8")) == Configured(scene_id="coop")
    with pytest.raises(ProtocolError, match="loaded_model"):
        decode((json.dumps({**line, "loaded_model": 3}) + "\n").encode("utf-8"))


def test_the_loaded_model_is_recorded_and_kept_by_a_cached_rerun(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plugin = tmp_path / "plugin"
    plugin.mkdir()
    shutil.copy(FAKE, plugin / FAKE.name)
    source = FAKE.with_name("worker.py").read_text(encoding="utf-8")
    line = (
        'configured: dict[str, Any] = {"type": "configured", "scene_id": message.get("scene_id")}'
    )
    assert source.count(line) == 1
    start = '"type": "configured", '
    patched = line.replace(start, start + '"loaded_model": "net_a", ')
    (plugin / "worker.py").write_text(source.replace(line, patched), encoding="utf-8")
    scenes = tmp_path / "scenes"
    write_scene(replace(cooperative_scene(), scene_id="coop"), scenes / "coop")
    out = tmp_path / "predictions"
    env = {"PATH": os.environ.get("PATH", "/usr/bin"), "HOME": str(tmp_path)}
    manifest = load_manifest(plugin / FAKE.name)

    def provenance(**options: Any) -> Mapping[str, object]:
        run_batch(
            manifest,
            scenes,
            out,
            "r1",
            RunOptions(**options),
            created_utc="2026-12-01T00:00:00Z",
            parent_env=env,
        )
        recorded = read_run_meta(out, "r1").provenance
        assert recorded is not None
        return recorded

    assert provenance()["loaded_model"] == "net_a"

    def refuse(*args: object, **kwargs: object) -> object:
        raise AssertionError("a cached run must not start a plugin process")

    monkeypatch.setattr("coperceive.models.batch.PluginProcess.start", refuse)
    assert provenance(force=True)["loaded_model"] == "net_a"
