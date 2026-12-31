# SPDX-License-Identifier: Apache-2.0
# pyright: reportPrivateUsage=false
"""The job spec of a run the desktop app submits, on the Python side.

``src-tauri/tests/plan_parity.rs`` holds ``app_job_specs.json`` to what the app writes for
each plan parity case. Here each of them is checked against the capsule format and against the
CLI's job spec of the same case, the app's own checks are held to the schema's patterns, and
the text the app runs on the login node (``src-tauri/src/job_spec_files.py``) writes the files
of a synthetic run, whose capsule is then exported.
"""

from __future__ import annotations

import getpass
import hashlib
import json
import socket
import subprocess
import sys
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, cast

import pytest
from coperceive.cli import main
from coperceive.repro.capsule_export import CapsuleRequest, export_capsule
from coperceive.repro.experiment import JobSpec
from coperceive.repro.export import check_card
from coperceive.repro.schema import validate_job
from coperceive.repro.scrub import leaks
from coperceive.store import write_scene

from tests.cooperative import cooperative_scene
from tests.fake_model_plugin import MANIFEST as FAKE
from tests.test_repro_capsule import _schema, _schema_problems

REPO = Path(__file__).resolve().parents[1]
PARITY = REPO / "tests" / "fixtures" / "plan_parity"
WRITER = REPO / "src-tauri" / "src" / "job_spec_files.py"
PLAN = "plan-1790000000-aabbccddeeff"
Json = dict[str, Any]


def _read(path: Path) -> Json:
    return json.loads(path.read_text(encoding="utf-8"))


APP = _read(PARITY / "app_job_specs.json")
RULES = _read(REPO / "tests" / "fixtures" / "job_spec_rules" / "cases.json")


@pytest.fixture(autouse=True)
def fixed_runtime_markers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the account, host and home the leak scan reads from the machine it runs on."""
    monkeypatch.setattr(getpass, "getuser", lambda: "zz9999")
    monkeypatch.setattr(socket, "gethostname", lambda: "node042.cluster.example")
    monkeypatch.setattr(socket, "getfqdn", lambda: "node042.cluster.example")
    monkeypatch.setattr(Path, "home", lambda: Path("/home/zz9999"))
    monkeypatch.setenv("USER", "zz9999")
    monkeypatch.setenv("LOGNAME", "zz9999")


# -- the committed specs ----------------------------------------------------------------------


@pytest.mark.parametrize("case", sorted(APP["jobs"]))
def test_the_apps_job_spec_of_a_parity_case_fits_the_format(case: str) -> None:
    job = APP["jobs"][case]
    assert validate_job(job) == []
    standalone = {"$ref": "#/$defs/job", "$defs": _schema()["$defs"]}
    assert _schema_problems(job, standalone) == []
    assert JobSpec.from_json(job).to_json() == job
    assert leaks(job) == []
    script = (PARITY / "app" / f"{case}.sbatch").read_bytes()
    assert job["script_sha256"] == hashlib.sha256(script).hexdigest()


def _changed(app: object, cli: object, at: str = "") -> set[str]:
    """The fields of two job specs that differ; a binding is named by its name."""
    if isinstance(app, dict) and isinstance(cli, dict):
        left, right = cast(Json, app), cast(Json, cli)
        found: set[str] = set()
        for key in {*left, *right}:
            where = f"{at}.{key}" if at else key
            missing = key not in left or key not in right
            found |= {where} if missing else _changed(left[key], right[key], where)
        return found
    if at == "bindings":
        both = cast(tuple[list[Json], list[Json]], (app, cli))
        rows = [{row["name"]: row for row in side} for side in both]
        assert list(rows[0]) == list(rows[1]), "the same names in the same order"
        return {
            changed.replace(f"{at}.{name}", f"{at}[{name}]")
            for name in rows[0]
            for changed in _changed(rows[0][name], rows[1][name], f"{at}.{name}")
        }
    return set() if app == cli else {at}


def test_the_apps_job_spec_is_the_clis_except_in_the_listed_fields() -> None:
    """``rerun_app_jobs.json`` is what the CLI writes now for each case, with the values that
    change from commit to commit as null (``tests/test_repro_rerun_parity.py``)."""
    cli = _read(PARITY / "rerun_app_jobs.json")["jobs"]
    cases = {case["name"] for case in _read(PARITY / "cases.json")["cases"]}
    assert set(APP["jobs"]) == set(cli) == cases
    listed = {row["field"] for row in APP["differences"]}
    assert all(row["why"] and row["cli"] != row["app"] for row in APP["differences"])
    seen: set[str] = set()
    for case, job in APP["jobs"].items():
        changed = _changed(job, cli[case])
        assert changed <= listed, f"{case}: {sorted(changed - listed)}"
        seen |= changed
        assert (job["renderer"]["name"], cli[case]["renderer"]["name"]) == ("app", "cli")
    # The two others are null in both files; the list says why.
    assert listed - seen == {"renderer.coperceive_commit", "bindings[manifest].sha256"}


def test_the_apps_checks_are_the_schemas_patterns() -> None:
    """Rust decides the same rows in ``src-tauri/src/job_spec.rs``."""
    defs = _schema()["$defs"]
    job = defs["job"]["properties"]
    options = job["options"]["items"]["properties"]
    nodes = {
        "name": defs["name"],
        "label": defs["label"],
        "option": options["value"],
        "option_name": options["name"],
        "fault": defs["fault_text_or_null"],
        "segment": job["slurm"]["properties"]["scratch_template"]["items"],
        "commit": defs["commit_or_null"],
    }
    assert {row["rule"] for row in RULES["cases"]} == set(nodes)
    for row in RULES["cases"]:
        problems = _schema_problems(row["text"], {**nodes[row["rule"]], "$defs": defs})
        assert (problems == []) is row["fits"], (row, problems)
    # A repair's option values follow the rule of a run's option values, which hold a path
    # as a binding instead of the text.
    repair_value = defs["text_row"]["properties"]["value"]
    for row in (row for row in RULES["cases"] if row["rule"] == "option"):
        problems = _schema_problems(row["text"], {**repair_value, "$defs": defs})
        assert (problems == []) is row["fits"], (row, problems)


# -- the files on the cluster -----------------------------------------------------------------


@dataclass(frozen=True)
class AppRun:
    """A run as the app leaves it: its output folder ``<results>/runs/<plan id>`` is the
    predictions root, and the run line reads the scenes where they lie."""

    scenes: Path
    out: Path
    planned: Path
    job: Json


def _main_ok(argv: list[str]) -> None:
    try:
        main(argv)
    except SystemExit as exc:
        assert not exc.code, argv


def _write(asked: Json) -> str:
    """Runs the app's text as the app does: by the run's python, with the request on stdin."""
    done = subprocess.run(
        [sys.executable, "-B", "-c", WRITER.read_text(encoding="utf-8")],
        input=json.dumps(asked).encode("utf-8"),
        capture_output=True,
        cwd=REPO,
        check=True,
    )
    return done.stdout.decode("ascii")


def _begin(out: Path) -> None:
    """What the app's shell text leaves before the python runs."""
    (out / ".slurm").mkdir(mode=0o700, parents=True)
    (out / ".slurm" / f"{PLAN}.job.json.step").write_text("step-1", encoding="utf-8")


def _asked(run: AppRun, **changes: object) -> Json:
    return {
        "step": "step-1",
        "text": json.dumps(run.job, indent=2) + "\n",
        "out": str(run.out),
        "manifest": str(FAKE.with_name("model-checkpoint.yaml")),
        "scenes": str(run.scenes),
        "raw": "",
        **changes,
    }


@pytest.fixture(scope="module")
def app_run(tmp_path_factory: pytest.TempPathFactory) -> AppRun:
    """A planned, run and scored job of the fake plugin. The CLI plans the same request into
    another folder: its listing is the one the app's must equal."""
    root = tmp_path_factory.mktemp("app-run")
    scenes, out = root / "scenes", root / "results" / "runs" / PLAN
    write_scene(replace(cooperative_scene(), scene_id="coop"), scenes / "coop")
    weights = root / "ck.zip"
    weights.write_bytes(b"synthetic checkpoint bytes\n" * 64)
    request = [
        *("model", "run", "--manifest", str(FAKE.with_name("model-checkpoint.yaml"))),
        *("--scenes", str(scenes), "--run-id", PLAN, "--option", f"checkpoint={weights}"),
    ]
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(socket, "gethostname", lambda: "node042.cluster.example")
        for name in ("SLURM_JOB_ID", "CUDA_VISIBLE_DEVICES"):
            patch.delenv(name, raising=False)
        _main_ok(
            [
                *(*request, "--evaluate", "--out", str(root / "cli")),
                *("--slurm", "--slurm-partition", "test-partition"),
                *("--slurm-python", "/opt/venv/bin/python"),
                *("--slurm-logs", str(root / "logs"), "--slurm-results", str(root / "results")),
                *("--slurm-scratch-template", "/scratch/$USER/$SLURM_JOB_ID"),
            ]
        )
        planned = root / "cli" / ".slurm"
        job = _read(planned / f"{PLAN}.job.json")
        # What the app writes in the fields where the two differ.
        job["renderer"] = {"name": "app", "coperceive_commit": None}
        job["slurm"]["job_name"] = f"coperceive-run-{PLAN}"
        job["script_sha256"] = "1f" * 32
        job["bindings"][0]["sha256"] = None
        run = AppRun(scenes=scenes, out=out, planned=planned, job=job)
        _begin(out)
        assert _write(_asked(run)) == "JOB_SPEC=ok\n"
        _main_ok([*request, "--evaluate", "--out", str(out)])
    return run


def test_the_files_lie_where_the_cli_puts_them_with_the_same_listing(app_run: AppRun) -> None:
    folder = app_run.out / ".slurm"
    assert sorted(path.name for path in folder.iterdir()) == [
        f"{PLAN}.job.json",
        f"{PLAN}.job.json.step",
        f"{PLAN}.scenes.txt",
    ], "and no half-written file is left"
    assert _read(folder / f"{PLAN}.job.json") == app_run.job
    listing = (folder / f"{PLAN}.scenes.txt").read_bytes()
    assert listing == (app_run.planned / f"{PLAN}.scenes.txt").read_bytes() != b""
    assert folder.stat().st_mode & 0o777 == 0o700


def test_the_capsule_of_an_app_run_records_its_job(app_run: AppRun) -> None:
    """The exporter's defaults find both files, so nothing has to be allowed or passed."""
    request = CapsuleRequest(run_id=PLAN, scenes_root=app_run.scenes, predictions_root=app_run.out)
    capsule = export_capsule(request)
    assert check_card(capsule) == []
    assert "job" not in cast(list[str], capsule["unknown"])
    job = json.loads(json.dumps(capsule["job"]))
    hashes = {row["name"]: row["sha256"] for row in job["bindings"]}
    listing = (app_run.out / ".slurm" / f"{PLAN}.scenes.txt").read_bytes()
    assert hashes["scenes"] == hashlib.sha256(listing).hexdigest()
    for row in job["bindings"]:
        row["sha256"] = None
    assert job == app_run.job, "the job is the app's, with only the hashes filled in"
    # A run an earlier app submitted has no spec: job null, only when that is allowed.
    spec = app_run.out / ".slurm" / f"{PLAN}.job.json"
    kept = spec.read_bytes()
    spec.unlink()
    try:
        older = export_capsule(replace(request, allow_no_job_spec=True))
    finally:
        spec.write_bytes(kept)
    assert older["job"] is None and "job" in cast(list[str], older["unknown"])


def test_a_request_that_cannot_be_written_is_one_line_and_writes_nothing(
    app_run: AppRun, tmp_path: Path
) -> None:
    unknown_key = json.dumps({**app_run.job, "capture": True})
    other_scene = json.dumps({**app_run.job, "scene_ids": ["it's not there \u00e9"]})
    no_model = json.dumps({**app_run.job, "model": None})
    path_inside = json.dumps({**app_run.job, "options": [{"name": "a", "value": "x=/data/y"}]})
    for name, changes in {
        "format": {"text": unknown_key},
        "model": {"text": no_model},
        "path": {"text": path_inside},
        "scene": {"text": other_scene},
        "scenes": {"scenes": str(tmp_path / "missing")},
        "json": {"text": "{"},
        "manifest": {"manifest": str(tmp_path / "missing.yaml")},
    }.items():
        out = tmp_path / name / PLAN
        answer = _write(_asked(app_run, out=str(out), **changes))
        assert answer.startswith("JOB_SPEC_NOTE=") and answer.count("\n") == 1, answer
        assert not out.exists(), name
        assert name != "model" or answer.endswith(": the job spec names no model\n"), answer
    # Any folder name is only a name here: nothing in it is a command.
    odd = tmp_path / 'it\'s "q" $HOME `id` -x \u00e9' / PLAN
    _begin(odd)
    assert _write(_asked(app_run, out=str(odd))) == "JOB_SPEC=ok\n"
    spec = odd / ".slurm" / f"{PLAN}.job.json"
    assert spec.is_file()
    # A submission that was given up meanwhile leaves the spec that was put back alone.
    spec.write_text("earlier", encoding="utf-8")
    answer = _write(_asked(app_run, out=str(odd), step="step-0"))
    assert answer.startswith("JOB_SPEC_NOTE=RuntimeError: this submission was given up"), answer
    spec.with_name(f"{PLAN}.job.json.step").unlink()
    assert _write(_asked(app_run, out=str(odd))) == answer
    assert spec.read_text(encoding="utf-8") == "earlier"
