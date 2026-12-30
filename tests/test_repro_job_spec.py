# SPDX-License-Identifier: Apache-2.0
# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportPrivateUsage=false
"""The job spec ``coperceive model run --slurm`` writes beside the job script.

Every plan here is made with the fake plugin on a synthetic scene. Nothing is submitted:
no test calls ``sbatch``.
"""

from __future__ import annotations

import getpass
import hashlib
import json
import os
import shlex
import socket
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from coperceive.cli import main
from coperceive.evaluation.predictions import read_run_meta, write_run
from coperceive.model import Scene
from coperceive.models import jobspec, slurm
from coperceive.models.batch import RunOptions, run_batch
from coperceive.models.jobspec import plan_job_spec
from coperceive.models.slurm import (
    SlurmPlan,
    job_spec_path,
    plan_sbatch,
    time_limit,
    write_plan,
    write_plan_files,
)
from coperceive.models.spec import Manifest, load_manifest, parse_manifest, select_model
from coperceive.repro.experiment import (
    Binding,
    BindingRef,
    Capture,
    Estimate,
    EstimateModel,
    Flags,
    JobOption,
    JobSpec,
    Slurm,
)
from coperceive.repro.schema import ReproError, validate_job
from coperceive.repro.scrub import leaks
from coperceive.robustness.spec import PerturbationSpec
from coperceive.store import write_scene

from tests.cooperative import cooperative_scene
from tests.fake_model_plugin import MANIFEST as FAKE
from tests.test_repro_capsule import _schema, _schema_problems

CHECKPOINT_MANIFEST = FAKE.with_name("model-checkpoint.yaml")
SCRATCH = "/scratch/$USER/$SLURM_JOB_ID"
CREATED = "2026-10-18T12:00:00Z"
PYTHON = Path("/opt/venv/bin/python")
Roots = tuple[Path, Path, Scene]


@pytest.fixture(autouse=True)
def fixed_runtime_markers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the account, host and home the leak scan reads from the machine it runs on."""
    monkeypatch.setattr(getpass, "getuser", lambda: "zz9999")
    monkeypatch.setattr(socket, "gethostname", lambda: "node042.cluster.example")
    monkeypatch.setattr(socket, "getfqdn", lambda: "node042.cluster.example")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: Path("/home/zz9999")))
    monkeypatch.setenv("USER", "zz9999")
    monkeypatch.setenv("LOGNAME", "zz9999")


@pytest.fixture
def roots(tmp_path: Path) -> Roots:
    scene = replace(cooperative_scene(), scene_id="coop")
    scenes = tmp_path / "scenes"
    write_scene(scene, scenes / "coop")
    return scenes, tmp_path / "predictions", scene


def _manifest(**changes: object) -> Manifest:
    """The fake manifest with other resources, modules or one more text option."""
    payload = cast(dict[str, Any], yaml.safe_load(FAKE.read_text(encoding="utf-8")))
    model = payload["models"]["default"]
    for key in ("gpu", "cpus", "memory_gb", "slurm_constraint"):
        if key in changes:
            model["resources"][key] = changes[key]
    if "modules" in changes:
        payload["environment"]["modules"] = changes["modules"]
    if "option" in changes:
        model["options"][str(changes["option"])] = {"type": "str", "default": ""}
    return parse_manifest(payload, source=FAKE)


def _plan(
    roots: Roots,
    tmp_path: Path,
    *,
    manifest: Manifest | None = None,
    scratch: str = SCRATCH,
    out: Path | None = None,
    results: Path | None = None,
    repo_root: Path | None = None,
    **options: object,
) -> SlurmPlan:
    scenes, default_out, scene = roots
    chosen = load_manifest(FAKE) if manifest is None else manifest
    return plan_sbatch(
        chosen,
        select_model(chosen, "default"),
        scenes_root=scenes,
        scenes={"coop": scene},
        run_id="r1",
        out_root=default_out if out is None else out,
        options=RunOptions(**cast(dict[str, Any], options)),
        python=PYTHON,
        logs_dir=tmp_path / "logs",
        results_dir=tmp_path / "results" if results is None else results,
        partition="test-partition",
        scratch_template=scratch,
        repo_root=repo_root,
    )


def _job(plan: SlurmPlan) -> JobSpec:
    assert plan.job_spec is not None, plan.job_spec_note
    assert plan.job_spec_note == ""
    document = json.loads(plan.job_spec)
    assert validate_job(document) == []
    standalone = {"$ref": "#/$defs/job", "$defs": _schema()["$defs"]}
    assert _schema_problems(document, standalone) == []
    job = JobSpec.from_json(document)
    assert job.to_json() == document
    return job


def _no_spec(plan: SlurmPlan) -> str:
    """The note of a plan that has no job spec: one line that starts the same way."""
    assert plan.job_spec is None
    note = plan.job_spec_note
    assert note.startswith("no r1.job.json written: ") and "\n" not in note
    # What it costs, and what the user can do about it.
    assert "; only a capsule of this run cannot be used to run it again. To get one, " in note
    assert note.endswith(" and plan again.")
    # The command prints "job <id>" for a submitted job; this line must not look like one.
    assert "job " not in note
    return note


def _opening_comment(job: JobSpec, out: Path, plugin: str = "fake") -> list[str]:
    """The comment that opens the job script (its lines 2 to 4), written again from the
    job spec: the job name, the estimate, and the folder the ``out`` binding stands for."""
    models = job.slurm.estimate.models
    sources = [
        "the manifest's resources (no earlier run with a timing split under --out)"
        if part.source == "manifest"
        else f"provenance.timings of the newest {plugin} {part.model} run under {out}"
        for part in models
    ]
    source = sources[0]
    if len(models) > 1:
        source = "; ".join(f"{p.model}: {text}" for p, text in zip(models, sources, strict=True))
    staging = sum(part.staging_s for part in models)
    conversion = sum(part.conversion_s for part in models)
    per_sample = sum(part.per_sample_s for part in models)
    samples = job.slurm.estimate.samples
    lines = [
        f"# {job.slurm.job_name}: emitted by coperceive model run in Slurm mode; "
        f"--time from {source}:",
        f"#   {staging:g} s staging + {conversion:g} s conversion + {per_sample:g} s/sample x "
        f"{samples} samples, rounded up to 10 min, doubled.",
    ]
    if len(models) > 1:
        parts = "; ".join(
            f"{p.model} {p.staging_s:g} s staging + {p.conversion_s:g} s conversion + "
            f"{p.per_sample_s:g} s/sample"
            for p in models
        )
        lines.append(f"#   summed over the models this run needs: {parts}.")
    # The estimate is also what the pinned limit was computed from.
    assert time_limit(per_sample, staging, samples, conversion) == job.slurm.time
    return lines


def _opens_with(plan: SlurmPlan, comment: list[str]) -> bool:
    lines = plan.script.splitlines()
    after = lines[1 + len(comment)]
    return lines[1 : 1 + len(comment)] == comment and after.startswith("# Compute nodes install")


# -- what a job spec holds --------------------------------------------------------------------


def test_a_plan_carries_a_job_spec_the_schema_accepts(roots: Roots, tmp_path: Path) -> None:
    plan = _plan(roots, tmp_path)
    job = _job(plan)
    assert job.kind == "model-run" and job.run_id == "r1" and job.model == "default"
    assert job.renderer.name == "cli"
    commit = job.renderer.coperceive_commit
    assert commit is None or (len(commit) == 40 and set(commit) <= set("0123456789abcdef"))
    assert job.script_sha256 == hashlib.sha256(plan.script.encode("utf-8")).hexdigest()
    assert job.scene_ids is None and job.agents is None and job.source is None
    assert job.options == () and job.perturbation is None
    assert job.flags == Flags(
        evaluate=False,
        eval_protocol=None,
        cache=True,
        hash_inputs=False,
        auto_dependencies=True,
        force=False,
        frame_timeout_s=None,
        run_timeout_s=None,
    )
    manifest_sha = hashlib.sha256(FAKE.read_bytes()).hexdigest()
    assert job.bindings == (
        Binding(name="manifest", kind="file", file_name="model.yaml", sha256=manifest_sha),
        Binding(name="scenes", kind="dir"),
        Binding(name="out", kind="dir"),
        Binding(name="python", kind="interpreter", file_name="python"),
        Binding(name="logs", kind="dir"),
        Binding(name="results", kind="dir"),
        Binding(name="coperceive", kind="dir"),
    )
    assert job.slurm.estimate == Estimate(
        samples=7,
        models=(EstimateModel("default", "manifest", 0.0, 0.0, 0.01),),
    )
    # The same inputs give the same text. The coperceive tree is a folder without a
    # checkout here, so no call of git with a time limit decides whether the texts agree.
    first = _plan(roots, tmp_path, repo_root=tmp_path)
    again = _plan(roots, tmp_path, repo_root=tmp_path)
    assert first.job_spec is not None and first.job_spec == again.job_spec
    assert _job(first).renderer.coperceive_commit is None
    # The text holds no path of this machine.
    assert plan.job_spec is not None
    assert str(tmp_path) not in plan.job_spec and "/opt/venv" not in plan.job_spec
    assert leaks(json.loads(plan.job_spec)) == []


def test_the_header_values_and_the_pinned_time_come_from_the_resolved_plan(
    roots: Roots, tmp_path: Path
) -> None:
    manifest = _manifest(
        gpu=True,
        cpus=8,
        memory_gb=16,
        slurm_constraint="feata|featb",
        modules=["compiler/12.2", "cuda/12.1"],
    )
    plan = _plan(roots, tmp_path, manifest=manifest)
    job = _job(plan)
    assert job.slurm == Slurm(
        job_name="model-fake-r1",
        partition="test-partition",
        gres="gpu:1",
        own_gres=False,
        constraint="feata|featb",
        own_constraint=False,
        cpus=8,
        mem_gb=16,
        time=plan.time,
        modules=("compiler/12.2", "cuda/12.1"),
        interpreter_module=None,
        scratch_template=("scratch", "$USER", "$SLURM_JOB_ID"),
        estimate=Estimate(
            samples=7,
            models=(EstimateModel("default", "manifest", 0.0, 0.0, 0.01),),
        ),
    )
    assert f"#SBATCH --time={job.slurm.time}" in plan.script
    # Whatever resolved the plan's values, the job spec repeats the plan: here a plan whose
    # GPU request and node features were set by something other than the manifest.
    scenes, out, _scene = roots
    own = replace(plan, gres="gpu:typea:1", constraint="feata&featb", time="1-02:00:00")
    text, note = plan_job_spec(
        own,
        manifest=manifest,
        model="default",
        run_id="r1",
        scenes_root=scenes,
        out_root=out,
        options=RunOptions(),
        python=PYTHON,
        logs_dir=tmp_path / "logs",
        results_dir=tmp_path / "results",
        repo_root=tmp_path,
    )
    assert note == "" and text is not None
    resolved = JobSpec.from_json(json.loads(text))
    assert (resolved.slurm.gres, resolved.slurm.constraint) == ("gpu:typea:1", "feata&featb")
    assert resolved.slurm.time == "1-02:00:00"
    assert resolved.renderer.coperceive_commit is None  # tmp_path is not a checkout


@pytest.mark.parametrize(
    ("gres", "constraint"),
    [(None, None), ("gpu:1", None), (None, "feata|featb"), ("gpu:typea:1", "feata&featb")],
)
def test_the_job_spec_says_which_header_values_the_run_set_itself(
    roots: Roots, tmp_path: Path, gres: str | None, constraint: str | None
) -> None:
    """A run's own GPU request and node features each write one comment line into the
    header, also when they equal the manifest's (the second case asks for exactly the
    manifest's ``gpu:1``). The job spec records both facts, and the comment lines of the
    script are written again from it alone."""
    manifest = _manifest(gpu=True, cpus=8, memory_gb=16, slurm_constraint="feata|featb")
    scenes, out, scene = roots
    plan = plan_sbatch(
        manifest,
        select_model(manifest, "default"),
        scenes_root=scenes,
        scenes={"coop": scene},
        run_id="r1",
        out_root=out,
        options=RunOptions(),
        python=PYTHON,
        logs_dir=tmp_path / "logs",
        results_dir=tmp_path / "results",
        partition="test-partition",
        scratch_template=SCRATCH,
        gres=gres,
        constraint=constraint,
    )
    job = _job(plan)
    assert job.slurm.own_gres == (gres is not None)
    assert job.slurm.own_constraint == (constraint is not None)
    assert job.slurm.gres == (gres or "gpu:1")
    assert job.slurm.constraint == (constraint or "feata|featb")
    again = [
        *(slurm.OWN_GRES_NOTE if job.slurm.own_gres else ()),
        *(slurm.OWN_CONSTRAINT_NOTE if job.slurm.own_constraint else ()),
    ]
    in_script = [line for line in plan.script.splitlines() if "this run's own request" in line]
    assert in_script == again


def test_the_selection_and_the_flags_are_recorded_as_given(roots: Roots, tmp_path: Path) -> None:
    agent = roots[2].agents[0].agent_id
    fault = PerturbationSpec.parse("pose_noise_xy=0.2,seed=3")
    job = _job(
        _plan(
            roots,
            tmp_path,
            scene_ids=("coop",),
            agent_ids=(agent,),
            source="single",
            evaluate=True,
            eval_protocol="legacy",
            cache=False,
            hash_inputs=True,
            auto_dependencies=False,
            force=True,
            frame_timeout_s=2.5,
            run_timeout_s=600.0,
            perturbation=fault,
        )
    )
    assert (job.scene_ids, job.agents, job.source) == (("coop",), (agent,), "single")
    assert job.perturbation == fault.canonical()
    assert job.flags == Flags(
        evaluate=True,
        eval_protocol="legacy",
        cache=False,
        hash_inputs=True,
        auto_dependencies=False,
        force=True,
        frame_timeout_s=2.5,
        run_timeout_s=600.0,
    )


@pytest.mark.parametrize("budget", [None, 500000])
def test_feature_capture_is_recorded_only_for_a_job_that_asks_for_it(
    roots: Roots, tmp_path: Path, budget: int | None
) -> None:
    plain = json.loads(str(_plan(roots, tmp_path).job_spec))
    assert "capture" not in plain["flags"]  # a job spec written before the key keeps its bytes
    plan = _plan(roots, tmp_path, capture_features=True, capture_max_bytes=budget)
    job = _job(plan)
    assert job.flags.capture == Capture(max_bytes=budget)
    assert json.loads(str(plan.job_spec))["flags"]["capture"] == {"max_bytes": budget}
    (line,) = [line for line in plan.script.splitlines() if " -m coperceive model run " in line]
    tail = " --capture-features" + ("" if budget is None else f" --capture-max-bytes {budget}")
    assert line.endswith(tail), line


# -- the estimate: what the script's opening comment is written from --------------------------


def test_the_opening_comment_of_the_script_can_be_written_again_from_the_job_spec(
    roots: Roots, tmp_path: Path
) -> None:
    """The comment states where ``--time`` came from. That depends on which earlier runs
    lie under ``--out``, so the same inputs give another comment on another day; the job
    spec records the values the comment was written from."""
    scenes, out, _scene = roots
    manifest = load_manifest(FAKE)
    before = _plan(roots, tmp_path)
    job = _job(before)
    assert [part.source for part in job.slurm.estimate.models] == ["manifest"]
    assert _opens_with(before, _opening_comment(job, out))

    # An earlier run with a timing split now lies under --out: the estimate is taken from it.
    env = {"PATH": os.environ.get("PATH", "/usr/bin"), "HOME": os.environ.get("HOME", "/tmp")}
    run_batch(manifest, scenes, out, "earlier", RunOptions(), created_utc=CREATED, parent_env=env)
    meta = read_run_meta(out, "earlier")
    assert meta.provenance is not None
    split = {
        "staging_s": 100.0,
        "conversion_s": 200.0,
        "inference_s": 70.0,
        "per_sample_s": 0.1,
        "wall_s": 300.0,
    }
    measured = replace(meta, provenance={**meta.provenance, "timings": split})
    write_run(out, "earlier", measured, [], force=True)
    after = _plan(roots, tmp_path)
    later = _job(after)
    assert later.slurm.estimate == Estimate(
        samples=7,
        models=(EstimateModel("default", "earlier-run", 100.0, 200.0, 0.1),),
    )
    assert after.estimate_source.startswith("provenance.timings")
    assert _opens_with(after, _opening_comment(later, out))
    # The two scripts differ in that comment, and each job spec gives its own script's again.
    assert after.script != before.script
    assert not _opens_with(after, _opening_comment(job, out))
    assert job.script_sha256 != later.script_sha256


def test_the_estimate_lists_every_model_the_job_runs_in_order(roots: Roots, tmp_path: Path) -> None:
    scenes, out, scene = roots
    manifest = load_manifest(FAKE.with_name("model-two.yaml"))
    plan = plan_sbatch(
        manifest,
        select_model(manifest, "b"),
        scenes_root=scenes,
        scenes={"coop": scene},
        run_id="r1",
        out_root=out,
        options=RunOptions(),
        python=PYTHON,
        logs_dir=tmp_path / "logs",
        results_dir=tmp_path / "results",
        partition="test-partition",
        scratch_template=SCRATCH,
    )
    job = _job(plan)
    assert job.model == "b"
    assert job.slurm.estimate.models == (
        EstimateModel("a", "manifest", 0.0, 0.0, 0.01),
        EstimateModel("b", "manifest", 0.0, 0.0, 0.01),
    )
    comment = _opening_comment(job, out)
    assert len(comment) == 3 and "summed over the models this run needs: a 0 s" in comment[2]
    assert _opens_with(plan, comment)


def test_no_job_spec_for_a_plan_without_an_estimate(roots: Roots, tmp_path: Path) -> None:
    """A plan made by hand, without the parts of its estimate, has nothing to record."""
    scenes, out, _scene = roots
    plan = _plan(roots, tmp_path)
    text, note = plan_job_spec(
        replace(plan, estimate_parts=()),
        manifest=load_manifest(FAKE),
        model="default",
        run_id="r1",
        scenes_root=scenes,
        out_root=out,
        options=RunOptions(),
        python=PYTHON,
        logs_dir=tmp_path / "logs",
        results_dir=tmp_path / "results",
        repo_root=tmp_path,
    )
    assert text is None
    assert "slurm.estimate.models is (), which the capsule format cannot hold" in note


def test_the_commit_of_the_coperceive_tree_is_asked_once_for_each_tree(
    roots: Roots, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each ask is a call of git, and a sweep plans one job for each cell."""
    asked: list[Path] = []

    def commit(root: Path) -> str:
        asked.append(root)
        return "ab" * 20

    monkeypatch.setattr(jobspec, "repo_commit", commit)
    tree = tmp_path / "tree"
    tree.mkdir()
    for _ in range(3):
        job = _job(_plan(roots, tmp_path, repo_root=tree))
        assert job.renderer.coperceive_commit == "ab" * 20
    assert asked == [tree.resolve()]


def test_every_path_the_plan_was_given_is_a_named_binding(roots: Roots, tmp_path: Path) -> None:
    folders = [tmp_path / name for name in ("raw", "media a", "media b", "artifacts")]
    for folder in folders:
        folder.mkdir()
    config = tmp_path / "eval.json"
    config.write_text("{}\n", encoding="utf-8")
    job = _job(
        _plan(
            roots,
            tmp_path,
            raw_root=folders[0],
            media_roots=(folders[1], folders[2]),
            artifacts_dir=folders[3],
            evaluate=True,
            eval_config=config,
            plugin_python=Path("/opt/plugin/bin/python3"),
        )
    )
    digest = hashlib.sha256(config.read_bytes()).hexdigest()
    assert job.bindings[7:] == (
        Binding(name="raw", kind="dir"),
        Binding(name="media-1", kind="dir"),
        Binding(name="media-2", kind="dir"),
        Binding(name="artifacts", kind="dir"),
        Binding(name="eval_config", kind="file", file_name="eval.json", sha256=digest),
        Binding(name="plugin_python", kind="interpreter", file_name="python3"),
    )
    assert [binding.name for binding in job.bindings[:7]] == [
        "manifest",
        "scenes",
        "out",
        "python",
        "logs",
        "results",
        "coperceive",
    ]


def test_an_option_that_names_a_path_is_a_binding_and_never_the_path(
    roots: Roots, tmp_path: Path
) -> None:
    scenes, out, scene = roots
    checkpoint = tmp_path / "weights-a.zip"
    checkpoint.write_bytes(b"not a real archive; nothing here reads it")
    manifest = load_manifest(CHECKPOINT_MANIFEST)
    plan = plan_sbatch(
        manifest,
        select_model(manifest, "default"),
        scenes_root=scenes,
        scenes={"coop": scene},
        run_id="r1",
        out_root=out,
        options=RunOptions(options={"checkpoint": str(checkpoint), "extra": "true"}),
        python=PYTHON,
        logs_dir=tmp_path / "logs",
        results_dir=tmp_path / "results",
        partition="test-partition",
        scratch_template=SCRATCH,
    )
    job = _job(plan)
    assert job.options == (
        JobOption("checkpoint", BindingRef("option-checkpoint")),
        JobOption("extra", "true"),
    )
    # The hash of a checkpoint is not taken when the job is planned.
    assert job.bindings[-1] == Binding(
        name="option-checkpoint", kind="file", file_name="weights-a.zip"
    )
    assert plan.job_spec is not None and str(checkpoint) not in plan.job_spec
    # Any other option whose value is an absolute path that exists is bound the same way.
    folder = tmp_path / "ckpt root"
    folder.mkdir()
    for value, kind, hint in ((folder, "dir", None), (checkpoint, "file", "weights-a.zip")):
        bound = _job(_plan(roots, tmp_path, options={"misbehave": str(value)}))
        assert bound.options == (JobOption("misbehave", BindingRef("option-misbehave")),)
        assert bound.bindings[-1] == Binding(name="option-misbehave", kind=kind, file_name=hint)


# -- shell-hostile values: each fits and round-trips, or there is no job spec, with the reason -


FITTING_VALUES = [
    "two words",
    "it's",
    'say "q"',
    "$HOME and ${USER}",
    "`id`",
    "-x",
    "--force",
    "caf\u00e9 \u00fc\u4e2d",
    "50%; x=1,y=2 | (a)",
    "weights/fusion-a.pth",
]
UNFIT_VALUES = [
    "a\\b",
    "someone@login",
    "x /etc",
    "line\nbreak",
    "192.0.2.1:8080",
]


@pytest.mark.parametrize("value", FITTING_VALUES)
def test_an_option_value_that_fits_round_trips_exactly(
    roots: Roots, tmp_path: Path, value: str
) -> None:
    plan = _plan(roots, tmp_path, options={"misbehave": value})
    job = _job(plan)
    assert job.options == (JobOption("misbehave", value),)
    # The script is rendered as before, with the value as one quoted word.
    assert "--option " + shlex.quote(f"misbehave={value}") in plan.script


@pytest.mark.parametrize("value", UNFIT_VALUES)
def test_an_option_value_that_does_not_fit_gives_no_job_spec_and_says_which(
    roots: Roots, tmp_path: Path, value: str
) -> None:
    plan = _plan(roots, tmp_path, options={"misbehave": value})
    note = _no_spec(plan)
    assert f"option misbehave is {value!r}, which the capsule format cannot hold" in note
    # Why: the rule for that value, in the words of the schema. And what to do.
    assert "(the rule: One line of text that is not a path, an address or a URL: " in note
    assert "no backslash, no '@', no numeric address with a port, no control character)" in note
    assert note.endswith(" To get one, change that value and plan again.")
    assert "--option " + shlex.quote(f"misbehave={value}") in plan.script


@pytest.mark.parametrize("value", ["/nowhere/abs/weights.pth", "~no-such-account-zz/weights"])
def test_an_option_spelled_as_a_path_that_does_not_exist_gives_no_job_spec(
    roots: Roots, tmp_path: Path, value: str
) -> None:
    """Without the file or the folder there, the binding's kind is not known."""
    plan = _plan(roots, tmp_path, options={"misbehave": value})
    note = _no_spec(plan)
    assert f"option misbehave is {value!r}, a path that does not exist on this machine" in note
    assert "To get one, pass a path that exists here, or a value that is not spelled" in note
    assert "--option " + shlex.quote(f"misbehave={value}") in plan.script


def test_paths_with_spaces_quotes_dollars_backticks_a_dash_and_other_scripts_stay_out(
    roots: Roots, tmp_path: Path
) -> None:
    """A path is never stored, so no character in one can keep a job spec from being written.
    Only a file's last segment is kept, and only when it fits the rule for a name."""
    scenes, _out, scene = roots
    odd = tmp_path / "-te st $x `y`" / 'it\'s "q" caf\u00e9'
    odd.mkdir(parents=True)
    hostile_scenes = odd / "sc enes"
    write_scene(scene, hostile_scenes / "coop")
    config = odd / '-cfg $x `y` it\'s "q" \u00e9.json'
    config.write_text("{}\n", encoding="utf-8")
    manifest = load_manifest(FAKE)
    plan = plan_sbatch(
        manifest,
        select_model(manifest, "default"),
        scenes_root=hostile_scenes,
        scenes={"coop": scene},
        run_id="r1",
        out_root=odd / "out",
        options=RunOptions(
            raw_root=odd,
            media_roots=(odd / "media",),
            artifacts_dir=odd,
            evaluate=True,
            eval_config=config,
        ),
        python=odd / "bin" / "python3.11",
        logs_dir=tmp_path / "logs",
        results_dir=odd / "results",
        partition="test-partition",
        scratch_template=SCRATCH,
    )
    job = _job(plan)
    assert plan.job_spec is not None
    text = plan.job_spec
    assert "te st" not in text and "sc enes" not in text and str(scenes) not in text
    by_name = {binding.name: binding for binding in job.bindings}
    assert by_name["eval_config"].file_name == config.name
    assert by_name["eval_config"].sha256 == hashlib.sha256(config.read_bytes()).hexdigest()
    assert by_name["python"].file_name == "python3.11"
    assert by_name["scenes"] == Binding(name="scenes", kind="dir")
    # A file name the format's rule for a name refuses is left out; the binding stays.
    at_sign = odd / "cfg@v2.json"
    at_sign.write_text("{}\n", encoding="utf-8")
    again = _job(_plan(roots, tmp_path, evaluate=True, eval_config=at_sign))
    digest = hashlib.sha256(at_sign.read_bytes()).hexdigest()
    assert again.bindings[-1] == Binding(name="eval_config", kind="file", sha256=digest)


# -- a plan whose values do not fit: the script as before, no job spec, one line that says why -


@pytest.mark.parametrize(
    "template",
    [
        "scratch/$SLURM_JOB_ID",
        "/scratch//$SLURM_JOB_ID",
        "/scratch/$SLURM_JOB_ID/",
        "/scratch/./$SLURM_JOB_ID",
    ],
)
def test_no_job_spec_when_the_scratch_template_does_not_fit_the_segment_list(
    roots: Roots, tmp_path: Path, template: str
) -> None:
    _scenes, out, _scene = roots
    plan = _plan(roots, tmp_path, scratch=template)
    note = _no_spec(plan)
    assert f"the scratch template {template!r} cannot be stored as path segments" in note
    assert note.endswith(" To get one, use a template of that form and plan again.")
    assert f'SCRATCH="{template}"' in plan.script
    path = write_plan(plan, out, "r1")
    assert path.read_text(encoding="utf-8") == plan.script
    assert not job_spec_path(out, "r1").exists()


def test_no_job_spec_for_a_module_name_or_an_option_name_the_format_refuses(
    roots: Roots, tmp_path: Path
) -> None:
    plan = _plan(roots, tmp_path, manifest=_manifest(modules=["compiler/12.2", "tool@1.2"]))
    note = _no_spec(plan)
    assert "slurm.modules[1] is 'tool@1.2', which the capsule format cannot hold" in note
    assert "module load tool@1.2" in plan.script
    long_name = "o" * 65
    plan = _plan(roots, tmp_path, manifest=_manifest(option=long_name), options={long_name: "x"})
    expected = f"option {long_name} is {long_name!r}, which the capsule format cannot hold"
    assert f"{expected} (is longer than 64 characters)" in _no_spec(plan)


@pytest.mark.parametrize(
    ("seconds", "words"),
    [
        (float("nan"), "--frame-timeout is nan, which is not a finite number"),
        (float("inf"), "--frame-timeout is inf, which is not a finite number"),
        (
            -1.0,
            "flags.frame_timeout_s is -1.0, which the capsule format cannot hold (is below 0)",
        ),
    ],
)
def test_no_job_spec_for_a_time_out_json_or_the_format_cannot_hold(
    roots: Roots, tmp_path: Path, seconds: float, words: str
) -> None:
    assert words in _no_spec(_plan(roots, tmp_path, frame_timeout_s=seconds))


def test_two_values_that_do_not_fit_are_counted_in_the_one_line(
    roots: Roots, tmp_path: Path
) -> None:
    manifest = _manifest(modules=["tool@1.2"])
    note = _no_spec(_plan(roots, tmp_path, manifest=manifest, options={"misbehave": "a\\b"}))
    assert "option misbehave is 'a\\\\b'" in note
    assert "(the first of 2 values that do not fit)" in note


def test_a_file_that_cannot_be_read_gives_no_job_spec_and_the_same_script(
    roots: Roots, tmp_path: Path
) -> None:
    config = tmp_path / "eval.json"
    plan = _plan(roots, tmp_path, evaluate=True, eval_config=config)  # the file is not there
    note = _no_spec(plan)
    assert "a file it needs could not be read (" in note and "eval.json" in note
    assert note.endswith(" To get one, make that file readable and plan again.")
    config.write_text("{}\n", encoding="utf-8")
    readable = _plan(roots, tmp_path, evaluate=True, eval_config=config)
    assert readable.job_spec is not None and readable.script == plan.script
    assert replace(plan, job_spec=readable.job_spec, job_spec_note="") == readable


def test_a_format_that_cannot_be_asked_gives_no_job_spec_and_the_same_script(
    roots: Roots, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _plan(roots, tmp_path)

    def broken(_instance: object, _definition: str) -> bool:
        raise ReproError("The repro card schema is not a JSON object.")

    monkeypatch.setattr(jobspec, "fits", broken)
    note = _no_spec(_plan(roots, tmp_path))
    assert "the capsule format in this coperceive could not be used (The repro card schema" in note
    assert note.endswith(" To get one, install coperceive again and plan again.")
    assert "could not be read" not in note
    assert _plan(roots, tmp_path).script == plan.script


def test_a_manifest_that_is_not_a_file_gives_no_job_spec(roots: Roots, tmp_path: Path) -> None:
    scenes, out, _scene = roots
    plan = _plan(roots, tmp_path)
    text, note = plan_job_spec(
        plan,
        manifest=replace(load_manifest(FAKE), source=None),
        model="default",
        run_id="r1",
        scenes_root=scenes,
        out_root=out,
        options=RunOptions(),
        python=PYTHON,
        logs_dir=tmp_path / "logs",
        results_dir=tmp_path / "results",
        repo_root=tmp_path,
    )
    assert text is None
    assert "the plugin manifest could not be hashed (manifest has no source file to hash)" in note
    assert note.endswith(" To get one, load the manifest from its file and plan again.")


# -- the files -------------------------------------------------------------------------------


def test_write_plan_puts_the_job_spec_beside_the_script(roots: Roots, tmp_path: Path) -> None:
    _scenes, out, _scene = roots
    plan = _plan(roots, tmp_path)
    path = write_plan(plan, out, "r1")
    spec = out / ".slurm" / "r1.job.json"
    assert job_spec_path(out, "r1") == spec
    assert spec.read_text(encoding="utf-8") == plan.job_spec
    assert spec.read_text(encoding="utf-8").endswith("}\n")
    job = _job(plan)
    assert hashlib.sha256(path.read_bytes()).hexdigest() == job.script_sha256
    assert sorted(item.name for item in (out / ".slurm").iterdir()) == [
        "r1.job.json",
        "r1.sbatch",
        "r1.scenes.txt",
    ]


def test_the_script_is_byte_identical_with_and_without_a_job_spec(
    roots: Roots, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _scenes, out, _scene = roots
    plan = _plan(roots, tmp_path)
    with_spec = write_plan(plan, out, "r1").read_bytes()
    assert job_spec_path(out, "r1").is_file()
    # The same plan with no job spec: the same script, and the stale spec is removed.
    bare = replace(plan, job_spec=None, job_spec_note="")
    assert write_plan(bare, out, "r1").read_bytes() == with_spec
    left = sorted(item.name for item in (out / ".slurm").iterdir())
    assert left == ["r1.sbatch", "r1.scenes.txt"]

    # A planner whose job spec step finds a value that does not fit renders the same plan.
    def refuse(*_args: object, **_kwargs: object) -> tuple[None, str]:
        return None, "no r1.job.json written: x"

    monkeypatch.setattr(slurm, "plan_job_spec", refuse)
    refused = _plan(roots, tmp_path)
    assert refused.job_spec is None and refused.job_spec_note == "no r1.job.json written: x"
    assert refused.script == plan.script
    assert replace(refused, job_spec=plan.job_spec, job_spec_note="") == plan


def test_a_job_spec_left_by_an_earlier_plan_is_removed_when_the_new_plan_has_none(
    roots: Roots, tmp_path: Path
) -> None:
    _scenes, out, _scene = roots
    write_plan(_plan(roots, tmp_path), out, "r1")
    assert job_spec_path(out, "r1").is_file()
    later = _plan(roots, tmp_path, manifest=_manifest(modules=["tool@1.2"]))
    path = write_plan(later, out, "r1")
    assert path.read_text(encoding="utf-8") == later.script
    assert not job_spec_path(out, "r1").exists()


def _slurm_argv(roots: Roots, tmp_path: Path, scratch: str) -> list[str]:
    scenes, out, _scene = roots
    return [
        "model",
        "run",
        "--manifest",
        str(FAKE),
        "--scenes",
        str(scenes),
        "--out",
        str(out),
        "--run-id",
        "r1",
        "--slurm",
        "--slurm-partition",
        "test-partition",
        "--slurm-logs",
        str(tmp_path / "logs"),
        "--slurm-results",
        str(tmp_path / "results"),
        "--slurm-scratch-template",
        scratch,
    ]


def test_the_command_says_where_the_job_spec_is(
    roots: Roots, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _scenes, out, _scene = roots
    main(_slurm_argv(roots, tmp_path, SCRATCH))
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == f"wrote {out / '.slurm' / 'r1.sbatch'}"
    assert lines[1] == f"wrote {out / '.slurm' / 'r1.job.json'}"
    assert lines[2].startswith("--time from ")
    document = json.loads((out / ".slurm" / "r1.job.json").read_text(encoding="utf-8"))
    assert validate_job(document) == []
    assert JobSpec.from_json(document).slurm.partition == "test-partition"


def test_the_command_still_plans_when_there_is_no_job_spec_and_says_why_in_one_line(
    roots: Roots, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _scenes, out, _scene = roots
    main(_slurm_argv(roots, tmp_path, "scratch/$SLURM_JOB_ID"))
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == f"wrote {out / '.slurm' / 'r1.sbatch'}"
    assert lines[1].startswith(
        "no r1.job.json written: the scratch template 'scratch/$SLURM_JOB_ID' cannot be"
    )
    assert lines[2].startswith("--time from ")
    assert 'SCRATCH="scratch/$SLURM_JOB_ID"' in lines
    assert (out / ".slurm" / "r1.sbatch").is_file()
    assert not (out / ".slurm" / "r1.job.json").exists()


def test_a_job_spec_that_cannot_be_written_never_stops_the_plan(
    roots: Roots, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _scenes, out, _scene = roots
    in_the_way = out / ".slurm" / "r1.job.json"
    in_the_way.mkdir(parents=True)  # something else has that name
    plan = _plan(roots, tmp_path)
    assert plan.job_spec is not None
    files = write_plan_files(plan, out, "r1")
    assert files.script == out / ".slurm" / "r1.sbatch"
    assert files.script.read_text(encoding="utf-8") == plan.script
    assert files.job_spec is None
    note = files.job_spec_note
    assert note.startswith("no r1.job.json written: the file could not be written (")
    assert "\n" not in note
    assert note.endswith(
        " To get one, make that path writable, or move what is there, and plan again."
    )
    assert in_the_way.is_dir()  # a folder is never removed
    assert write_plan(plan, out, "r1") == files.script
    # The command goes on after the script is written: it says so and prints the script.
    main(_slurm_argv(roots, tmp_path, SCRATCH))
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == f"wrote {out / '.slurm' / 'r1.sbatch'}"
    assert lines[1].startswith("no r1.job.json written: the file could not be written (")
    assert lines[2].startswith("--time from ")
    assert lines[3] == "#!/bin/bash"
    assert lines[-1] == 'exit "$RC"'


def test_a_stale_job_spec_that_cannot_be_removed_is_named_and_never_stops_the_plan(
    roots: Roots, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _scenes, out, _scene = roots
    write_plan(_plan(roots, tmp_path), out, "r1")
    later = _plan(roots, tmp_path, manifest=_manifest(modules=["tool@1.2"]))
    reason = _no_spec(later)

    def refuse(self: Path, missing_ok: bool = False) -> None:
        raise PermissionError(13, "Permission denied", str(self))

    monkeypatch.setattr(Path, "unlink", refuse)
    files = write_plan_files(later, out, "r1")
    monkeypatch.undo()
    assert files.script.read_text(encoding="utf-8") == later.script
    assert files.job_spec is None and job_spec_path(out, "r1").is_file()
    note = files.job_spec_note
    assert note.startswith(reason + " The r1.job.json that is there was written for another ")
    assert "script and could not be removed (" in note
    assert note.endswith("; delete it.") and "\n" not in note


# -- a sweep: one job spec for each cell, or one line for each cell that has none --------------


def _sweep_argv(roots: Roots, tmp_path: Path, scratch: str, *more: str) -> list[str]:
    scenes, out, _scene = roots
    return [
        "robustness",
        "sweep",
        "pose_noise_xy: [0.0, 1.0]\nseeds: [0]",
        "--manifest",
        str(FAKE),
        "--scenes",
        str(scenes),
        "--out",
        str(out),
        "--run-id",
        "cell",
        "--slurm",
        "--slurm-partition",
        "test-partition",
        "--slurm-scratch-template",
        scratch,
        "--slurm-python",
        str(PYTHON),
        "--slurm-logs",
        str(tmp_path / "logs"),
        "--slurm-results",
        str(tmp_path / "results"),
        *more,
    ]


def test_a_sweep_writes_a_job_spec_for_every_cell(
    roots: Roots, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _scenes, out, _scene = roots
    main(_sweep_argv(roots, tmp_path, SCRATCH))
    printed = capsys.readouterr().out
    scripts = sorted((out / ".slurm").glob("cell-*.sbatch"))
    assert len(scripts) == 2
    faults: set[str | None] = set()
    for script in scripts:
        document = json.loads(script.with_suffix(".job.json").read_text(encoding="utf-8"))
        assert validate_job(document) == []
        job = JobSpec.from_json(document)
        assert job.run_id == script.stem
        assert job.script_sha256 == hashlib.sha256(script.read_bytes()).hexdigest()
        assert _opening_comment(job, out) == script.read_text(encoding="utf-8").splitlines()[1:3]
        faults.add(job.perturbation)
    assert len(faults) == 2 and None not in faults  # each cell records its own fault spec
    # One "wrote" line for each script, as before; the job specs are counted in one line.
    assert printed.count("wrote ") == 2
    assert "job specs beside the scripts: 2 of 2" in printed.splitlines()
    assert "written:" not in printed


def test_a_sweep_says_for_each_cell_why_it_has_no_job_spec(
    roots: Roots, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _scenes, out, _scene = roots
    main(_sweep_argv(roots, tmp_path, SCRATCH))
    capsys.readouterr()
    scripts = sorted((out / ".slurm").glob("cell-*.sbatch"))
    assert all(script.with_suffix(".job.json").is_file() for script in scripts)
    # The same cells with a scratch template the format cannot hold: every script is written
    # again, the job specs of the earlier plan are removed, and each cell says why.
    main(_sweep_argv(roots, tmp_path, "scratch/$SLURM_JOB_ID"))
    lines = capsys.readouterr().out.splitlines()
    assert sorted((out / ".slurm").glob("cell-*.sbatch")) == scripts
    assert list((out / ".slurm").glob("*.job.json")) == []
    for script in scripts:
        assert 'SCRATCH="scratch/$SLURM_JOB_ID"' in script.read_text(encoding="utf-8")
        at = lines.index(f"wrote {script}")
        assert lines[at + 1].startswith(
            f"no {script.stem}.job.json written: the scratch template 'scratch/$SLURM_JOB_ID'"
        )
        assert lines[at + 1].endswith(" and plan again.")
    assert sum(line.startswith("wrote ") for line in lines) == 2
    assert "job specs beside the scripts: 0 of 2" in lines
    assert any("no job submitted" in line for line in lines)


def test_a_sweep_with_an_option_value_that_does_not_fit_still_writes_every_script(
    roots: Roots, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _scenes, out, _scene = roots
    main(_sweep_argv(roots, tmp_path, SCRATCH, "--option", "misbehave=a\\b"))
    lines = capsys.readouterr().out.splitlines()
    scripts = sorted((out / ".slurm").glob("cell-*.sbatch"))
    assert len(scripts) == 2
    assert list((out / ".slurm").glob("*.job.json")) == []
    notes = [line for line in lines if " written: " in line]
    assert len(notes) == 2
    for script, note in zip(scripts, sorted(notes), strict=True):
        assert "--option " + shlex.quote("misbehave=a\\b") in script.read_text(encoding="utf-8")
        assert note.startswith(f"no {script.stem}.job.json written: option misbehave is 'a\\\\b'")
        assert note.endswith(" To get one, change that value and plan again.")
    assert sum(line.startswith("wrote ") for line in lines) == 2
    assert "job specs beside the scripts: 0 of 2" in lines
