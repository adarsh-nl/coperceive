# SPDX-License-Identifier: Apache-2.0
"""The fault spec of a planned job in its job spec and in a capsule (``job.perturbation``).

The canonical text of a version 2 spec escapes a quote, a backslash, a control character and
every character outside ASCII in an id with a backslash. The rule of the field takes exactly
those escapes on top of the rule for free text, so such a spec gets a job spec and a capsule,
and the capsule's job is planned again byte for byte. An escape counts as a character that is
not an ASCII letter or digit, so a path straight after one is refused as after a space. Every
text the field took before is still taken, and the size bound is the same.

The run is made with the fake plugin on a synthetic scene: planned with ``model run --slurm``
(nothing is submitted), run and scored on this machine, and exported. The checkpoint is a few
synthetic bytes; the account, host and home the leak scan reads are pinned.
"""

from __future__ import annotations

import getpass
import json
import socket
from pathlib import Path
from typing import Any

import pytest
from coperceive.cli import main
from coperceive.models.batch import RunOptions
from coperceive.models.slurm import coperceive_root, plan_sbatch
from coperceive.models.spec import load_manifest, select_model
from coperceive.repro.export import check_card
from coperceive.repro.schema import fits, validate_card, validate_job
from coperceive.repro.scrub import leaks
from coperceive.robustness.spec import AgentFaults, PerturbationSpec, load_perturbation
from coperceive.store import read_scene
from hypothesis import given, settings
from hypothesis import strategies as st

from tests.fake_model_plugin import MANIFEST as FAKE
from tests.fault_ids import HOSTILE, write_hostile_scene

CHECKPOINT_MANIFEST = FAKE.with_name("model-checkpoint.yaml")
RULE = "fault_text_or_null"
RUN = "r1"
PYTHON = "/opt/venv/bin/python"
SCRATCH = "/scratch/$USER/$SLURM_JOB_ID"
SPEC = PerturbationSpec(
    seed=4,
    pose_noise_xy=0.1,
    agents=((HOSTILE, AgentFaults(pose_offset_x=2.0, time_offset_ms=100.0)),),
)
TEXT = SPEC.canonical()


def _home(cls: type[Path]) -> Path:
    return Path("/home/zz9999")


@pytest.fixture(autouse=True)
def fixed_runtime_markers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the account, host and home the scrubber and the leak scan read from this machine."""
    monkeypatch.setattr(getpass, "getuser", lambda: "zz9999")
    monkeypatch.setattr(socket, "gethostname", lambda: "node042.cluster.example")
    monkeypatch.setattr(socket, "getfqdn", lambda: "node042.cluster.example")
    monkeypatch.setattr(Path, "home", classmethod(_home))
    monkeypatch.setenv("USER", "zz9999")
    monkeypatch.setenv("LOGNAME", "zz9999")
    for name in ("SLURM_JOB_ID", "CUDA_VISIBLE_DEVICES"):
        monkeypatch.delenv(name, raising=False)


# --- the rule of the field --------------------------------------------------------------------

#: Texts the field took before: version 1 specs, and version 2 specs whose ids need no escape.
TAKEN_BEFORE = [
    "latency_frames=1,seed=0",
    "pose_noise_xy=0.2,pose_noise_yaw=0.5,seed=7",
    "agent_dropout=0.25,max_agents=2,packet_loss=0.1,seed=3",
    PerturbationSpec(agents=(("car-2", AgentFaults(pose_offset_x=0.5)),)).canonical(),
    "km/h and 1/2",
]


def _spec_with_id(agent_id: str) -> str:
    return PerturbationSpec(agents=((agent_id, AgentFaults(pose_offset_yaw=10.0)),)).canonical()


@pytest.mark.parametrize("text", TAKEN_BEFORE)
def test_every_text_the_field_took_before_is_still_taken(text: str) -> None:
    assert fits(text, "label_or_null")
    assert fits(text, RULE)


@pytest.mark.parametrize(
    "agent_id",
    [HOSTILE, 'say "hi"', "a\\b", "line\nbreak", "tab\there", "caf\u00e9", "\u2028", "\x7f"],
)
def test_a_version_2_text_whose_id_needs_an_escape_fits(agent_id: str) -> None:
    text = _spec_with_id(agent_id)
    assert "\\" in text and not fits(text, "label_or_null")  # the rule before refused it
    assert fits(text, RULE)
    assert load_perturbation(text).canonical() == text


@pytest.mark.parametrize(
    ("text", "why"),
    [
        ("a\\qb", "a backslash that starts no JSON escape"),
        ("a\\u12", "a short unicode escape"),
        ("end\\", "a backslash at the end"),
        (_spec_with_id("/data/lab"), "an id that is an absolute path"),
        (_spec_with_id("~me"), "an id that is a home path"),
        (_spec_with_id("C:\\data"), "an id that is a Windows path"),
        (_spec_with_id("\\Users\\me"), "an id that is a Windows path without a drive"),
        (_spec_with_id("lab \\data"), "a Windows path without a drive after a space"),
        (_spec_with_id("\\\\server\\share"), "an id that is a Windows share"),
        (_spec_with_id("me@host"), "an id with an account name"),
        (_spec_with_id("192.0.2.1:8080"), "an id that is an address with a port"),
        # An escape stands for a character that is not an ASCII letter or digit, so a path
        # can start straight after one, as after a space.
        (_spec_with_id("\u00e9/data/lab"), "a path after a letter outside ASCII"),
        (_spec_with_id("\t/home/x"), "a path after a tab"),
        (_spec_with_id("\t~me"), "a home path after a tab"),
        (_spec_with_id("\u00e9C:\\data"), "a Windows path after a letter outside ASCII"),
        (_spec_with_id("x\\\\server\\share"), "a Windows share after a letter"),
        # Escapes that canonical JSON never writes: a printable ASCII character, upper-case hex.
        ('{"a\\u002fhome\\u002fx":1}', "a slash written as an escape"),
        ("me\\u0040host", "an at sign written as an escape"),
        ("caf\\u00E9", "upper-case hex digits"),
        ("line\nbreak", "a raw line break"),
        ("seed=0\n", "a trailing line feed"),
        ("", "an empty text"),
        ("x" * 2049, "more than 2048 characters"),
    ],
)
def test_the_field_still_refuses_what_free_text_refuses(text: str, why: str) -> None:
    assert not fits(text, RULE), why


def test_a_missing_fault_spec_is_null() -> None:
    assert fits(None, RULE)


_ids = st.text(alphabet=st.characters(exclude_characters="/~@\\"), min_size=1, max_size=4)


@settings(max_examples=80, deadline=None)
@given(st.dictionaries(_ids, st.floats(min_value=-50, max_value=50), min_size=1, max_size=4))
def test_any_spec_whose_ids_hold_no_slash_tilde_at_or_backslash_fits(
    offsets: dict[str, float],
) -> None:
    """Short ids of any other characters, control characters and letters outside ASCII
    included; the bound is pinned by the next test."""
    spec = PerturbationSpec(
        seed=1,
        agents=tuple((agent_id, AgentFaults(pose_offset_x=x)) for agent_id, x in offsets.items()),
    )
    assert fits(spec.canonical(), RULE)


def test_the_bound_is_2048_characters_of_the_text_with_its_escapes() -> None:
    """A letter outside ASCII is one character of the id and six of the text (``\\u00e9``):
    the bound counts the text, escapes included."""
    fill = 2048 - len(_spec_with_id("a")) + 1 - 6 * 300
    at_bound = _spec_with_id("\u00e9" * 300 + "a" * fill)
    assert len(at_bound) == 2048 and fits(at_bound, RULE)
    over = _spec_with_id("\u00e9" * 300 + "a" * (fill + 1))
    assert len(over) == 2049 and not fits(over, RULE)


# --- a planned job, its capsule and its rerun ---------------------------------------------------


def _main_ok(argv: list[str]) -> None:
    try:
        main(argv)
    except SystemExit as exc:
        assert not exc.code, argv


@pytest.fixture
def finished(tmp_path: Path) -> Path:
    """A job planned and run with ``--perturb TEXT``, scored, and its capsule written."""
    scenes = tmp_path / "scenes"
    write_hostile_scene(scenes)
    weights = tmp_path / "weights" / "ck.zip"
    weights.parent.mkdir()
    weights.write_bytes(b"synthetic checkpoint bytes\n" * 64)
    common = [
        *("model", "run", "--manifest", str(CHECKPOINT_MANIFEST), "--scenes", str(scenes)),
        *("--out", str(tmp_path / "predictions"), "--run-id", RUN),
        *("--option", f"checkpoint={weights}", "--evaluate", "--perturb", TEXT),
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


def test_the_job_spec_and_the_capsule_hold_the_text_and_the_capsule_checks_out(
    finished: Path,
) -> None:
    job_spec = finished / "predictions" / ".slurm" / f"{RUN}.job.json"
    job: dict[str, Any] = json.loads(job_spec.read_text(encoding="utf-8"))
    assert job["perturbation"] == TEXT
    assert validate_job(job) == []
    capsule: dict[str, Any] = json.loads((finished / "capsule.json").read_text(encoding="utf-8"))
    assert validate_card(capsule) == []
    assert check_card(capsule) == []
    assert leaks(capsule) == []
    assert capsule["job"]["perturbation"] == TEXT
    assert capsule["experiment"]["fault"] == SPEC.to_json() == capsule["perturbation"]
    assert capsule["experiment"]["seeds"]["fault"] == 4


def test_the_capsules_job_is_planned_again_byte_for_byte(
    finished: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    slurm = finished / "predictions" / ".slurm"
    script = (slurm / f"{RUN}.sbatch").read_bytes()
    paths = {
        "manifest": str(CHECKPOINT_MANIFEST),
        "scenes": str(finished / "scenes"),
        "out": str(finished / "predictions"),
        "python": PYTHON,
        "logs": str(finished / "logs"),
        "results": str(finished / "res"),
        "coperceive": str(coperceive_root()),
        "option-checkpoint": str(finished / "weights" / "ck.zip"),
    }
    binds = [word for name, path in paths.items() for word in ("--bind", f"{name}={path}")]
    capsys.readouterr()
    main(["repro", "rerun", str(finished / "capsule.json"), *binds, "--run-id", RUN])
    printed = capsys.readouterr()
    assert (slurm / f"{RUN}.sbatch").read_bytes() == script
    assert "records, byte for byte" in printed.out
    assert printed.err == ""


def test_a_text_over_the_bound_gets_no_job_spec_and_the_line_says_why(tmp_path: Path) -> None:
    """The bound of the field stays 2048 characters; the script is written all the same."""
    long_id = "u" * 2100
    scenes = tmp_path / "scenes"
    write_hostile_scene(scenes, long_id)
    manifest = load_manifest(FAKE)
    spec = PerturbationSpec(agents=((long_id, AgentFaults(pose_offset_x=1.0)),))
    plan = plan_sbatch(
        manifest,
        select_model(manifest, "default"),
        scenes_root=scenes,
        scenes={"coop": read_scene(scenes / "coop")},
        run_id=RUN,
        out_root=tmp_path / "out",
        options=RunOptions(perturbation=spec),
        python=Path(PYTHON),
        logs_dir=tmp_path / "logs",
        results_dir=tmp_path / "results",
        partition="cpu",
        scratch_template=SCRATCH,
    )
    assert plan.job_spec is None
    assert plan.job_spec_note.startswith(f"no {RUN}.job.json written: perturbation is ")
    assert "longer than 2048 characters" in plan.job_spec_note
    assert "--perturb" in plan.script
