# SPDX-License-Identifier: Apache-2.0
# pyright: reportPrivateUsage=false
"""Runs of a registered model codebase: the commit a run imported, the interpreter recorded
with the clone, and the build step for compiled extensions that writes nothing into the clone.

The clones are real git repositories of synthetic files in ``tmp_path`` (or, for the clone
command, the fake ``git`` of ``tests/test_model_codebase.py``); nothing reaches the network.
The build step runs a stand-in setup script that writes files named like a compiled module:
no compiler is needed, and nothing here is a real extension.
"""

from __future__ import annotations

import importlib.machinery
import json
import os
import shutil
import stat
import subprocess
import sys
import sysconfig
import types
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from coperceive.cli import main
from coperceive.evaluation.predictions import read_run_meta
from coperceive.models import batch, codebase
from coperceive.models.batch import RunOptions, run_batch
from coperceive.models.codebase import (
    BUILD_MESSAGES,
    BUILD_SCRIPT,
    CodeError,
    clone_folder,
    plan_build,
    plan_clone,
    registered_python,
    shell_quote,
)
from coperceive.models.protocol import Hello, ProtocolError, decode, encode
from coperceive.models.spec import (
    ModelSpecError,
    load_manifest,
    parse_manifest,
    render_argv,
    select_model,
)
from coperceive.store import write_scene

from tests.cooperative import cooperative_scene
from tests.fake_model_plugin import MANIFEST as FAKE
from tests.opencood_plugin import (
    MANIFEST,
    PLUGIN_DIR,
    copy_plugin_for_tests,
    load,
    write_checkpoint,
)
from tests.test_model_codebase import COMMIT, FAKE_GIT, FAKE_SWITCHES, URL
from tests.test_opencood_codebase import (
    MODEL,
    _configure,
    _errors,
    _files,
    _git,
    _make_clone,
    _private,
)

PYTHON = "/opt/envs/model-a/bin/python"
SUFFIX = str(sysconfig.get_config_var("EXT_SUFFIX") or ".so")
STANDIN_SETUP = f"""import os
import sys

# A stand-in for a repository's setup script: no compiler, files named like a build's.
assert sys.argv[1:] == ["build_ext", "--inplace"], sys.argv
mode = os.environ.get("STANDIN_MODE", "ok")
if mode == "fail":
    sys.exit(3)
if mode in ("intrude", "intrude-fail"):
    with open(os.path.join(os.environ["STANDIN_CLONE"], "toy", "fast{SUFFIX}"), "wb") as out:
        out.write(b"written into the clone")
if mode == "intrude-fail":
    sys.exit(3)
if mode in ("ok", "intrude"):
    with open(os.path.join("toy", "fast.c"), "w") as out:
        out.write("/* generated */\\n")
    with open(os.path.join("toy", "fast{SUFFIX}"), "wb") as out:
        out.write(b"named like a compiled module")
"""


def _codebase() -> Any:
    return load("opencood_codebase")


@pytest.fixture
def package(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """``toy`` imported fresh; the import path, finders and bytecode flag reset afterwards."""
    for module in ("opencood_codebase", "engine", "worker"):
        load(module)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(sys, "meta_path", list(sys.meta_path))
    monkeypatch.setattr(sys, "dont_write_bytecode", False)
    yield "toy"
    for loaded in [key for key in sys.modules if key == "toy" or key.startswith("toy.")]:
        del sys.modules[loaded]


def _toy_clone(tmp_path: Path) -> Path:
    return _make_clone(
        tmp_path,
        {"toy/__init__.py": "VALUE = 1\n", "toy/utils.py": "", "toy/setup.py": STANDIN_SETUP},
    )


# -- the interpreter recorded with the clone ------------------------------------------------


@pytest.fixture
def fake_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    git = bin_dir / "git"
    git.write_text(FAKE_GIT, encoding="utf-8")
    git.chmod(git.stat().st_mode | stat.S_IXUSR)
    log = tmp_path / "git.log"
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setenv("FAKE_GIT_LOG", str(log))
    for name in FAKE_SWITCHES:
        monkeypatch.delenv(name, raising=False)
    umask = os.umask(0o022)
    yield log
    os.umask(umask)


def _run_clone(tmp_path: Path, python: str | None) -> tuple[Path, subprocess.CompletedProcess[str]]:
    plan = plan_clone(URL, COMMIT, "example_pkg", python, str(tmp_path / "results"))
    done = subprocess.run(
        ["sh", "-c", plan.command], capture_output=True, text=True, timeout=60, check=False
    )
    return Path(plan.target), done


@pytest.mark.usefixtures("fake_git")
@pytest.mark.parametrize(
    "python", [PYTHON, None, "/opt/envs/mod\u00e8le/bin/python", "/opt/envs/it's/bin/python"]
)
def test_a_checked_clone_records_the_registered_interpreter_beside_it(
    tmp_path: Path, python: str | None
) -> None:
    target, done = _run_clone(tmp_path, python)
    assert done.returncode == 0, done.stderr
    record = Path(f"{target}.python")
    assert record.read_text(encoding="utf-8") == f"{python or ''}\n"
    assert stat.S_IMODE(record.stat().st_mode) & 0o022 == 0
    assert registered_python(str(target)) == python
    # A second clone command with another interpreter replaces the record, nothing else.
    _, again = _run_clone(tmp_path, "/opt/envs/model-b/bin/python")
    assert again.returncode == 0, again.stderr
    assert registered_python(str(target)) == "/opt/envs/model-b/bin/python"


@pytest.mark.usefixtures("fake_git")
def test_a_clone_that_fails_its_check_records_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_GIT_STATUS", " M changed.py")
    target, done = _run_clone(tmp_path, PYTHON)
    assert done.returncode == 6
    assert not Path(f"{target}.python").exists()


def _record(tmp_path: Path, text: str = f"{PYTHON}\n") -> Path:
    folder = tmp_path / "results" / "coperceive-models" / "github.com" / "o" / "r" / COMMIT
    folder.mkdir(parents=True)
    Path(f"{folder}.python").write_text(text, encoding="utf-8")
    _private(tmp_path / "results" / "coperceive-models")
    return folder


def test_the_record_gives_the_interpreter_and_an_empty_one_gives_none(tmp_path: Path) -> None:
    folder = _record(tmp_path)
    assert registered_python(str(folder)) == PYTHON
    Path(f"{folder}.python").write_text("\n", encoding="utf-8")
    assert registered_python(str(folder)) is None
    Path(f"{folder}.python").unlink()
    assert registered_python(str(folder)) is None  # a clone made before records existed


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ("group-writable record", "is writable by the group or by others"),
        ("group-writable holder", "is writable by the group or by others"),
        ("record of another account", "is owned by another account"),
        ("record is a symbolic link", "is not a plain file"),
        ("coperceive-models is a symbolic link", "is not a folder (or is a symbolic link)"),
        ("two lines", "is not one line"),
        ("no final line break", "is not one line"),
        ("relative interpreter", "does not hold a full interpreter path"),
        ("interpreter with a space", "does not hold a full interpreter path"),
        ("interpreter with '!'", "does not hold a full interpreter path"),
        ("not UTF-8", "is not UTF-8 text"),
    ],
)
def test_a_record_another_account_could_write_or_that_is_malformed_is_refused(
    tmp_path: Path, change: str, why: str
) -> None:
    folder = _record(tmp_path)
    record = Path(f"{folder}.python")
    uid: int | None = None
    if change == "group-writable record":
        record.chmod(0o664)
    elif change == "group-writable holder":
        folder.parent.chmod(0o775)
    elif change == "record of another account":
        uid = os.getuid() + 1
    elif change == "record is a symbolic link":
        target = tmp_path / "elsewhere.python"
        target.write_text(f"{PYTHON}\n", encoding="utf-8")
        record.unlink()
        record.symlink_to(target)
    elif change == "coperceive-models is a symbolic link":
        work = tmp_path / "results" / "coperceive-models"
        work.rename(tmp_path / "real-models")
        work.symlink_to(tmp_path / "real-models")
    elif change == "two lines":
        record.write_text(f"{PYTHON}\n/usr/bin/python3\n", encoding="utf-8")
    elif change == "no final line break":
        record.write_text(PYTHON, encoding="utf-8")
    elif change == "relative interpreter":
        record.write_text("envs/bin/python\n", encoding="utf-8")
    elif change == "interpreter with a space":
        record.write_text("/opt/my envs/bin/python\n", encoding="utf-8")
    elif change == "interpreter with '!'":
        record.write_text("/opt/env!x/bin/python\n", encoding="utf-8")
    else:
        record.write_bytes(b"/opt/\xe9/python\n")
    with pytest.raises(CodeError) as caught:
        registered_python(str(folder), uid=uid)
    message = str(caught.value)
    assert why in message
    assert message.startswith("The interpreter recorded beside the clone cannot be used: ")
    assert "--plugin-python" in message


@pytest.mark.parametrize(
    "folder",
    [
        f"results/coperceive-models/github.com/o/r/{COMMIT}",
        f"/results/coperceive-models/github.com/o/r/{COMMIT}/",
        f"/results//coperceive-models/github.com/o/r/{COMMIT}",
        f"/results/../coperceive-models/github.com/o/r/{COMMIT}",
        f"/results/./coperceive-models/github.com/o/r/{COMMIT}",
        f"/results/models/github.com/o/r/{COMMIT}",
        f"/results/coperceive-models/gitlab.com/o/r/{COMMIT}",
        f"/results/coperceive-models/github.com/o.x/r/{COMMIT}",
        f"/results/coperceive-models/github.com/o/r/{COMMIT[:12]}",
        f"/results/coperceive-models/github.com/o/r/{COMMIT.upper()}",
        f"/re sults/coperceive-models/github.com/o/r/{COMMIT}",
        f"/re$ults/coperceive-models/github.com/o/r/{COMMIT}",
        f"/re'sults/coperceive-models/github.com/o/r/{COMMIT}",
        f'/re"sults/coperceive-models/github.com/o/r/{COMMIT}',
        f"/re`sults/coperceive-models/github.com/o/r/{COMMIT}",
        f"/re!sults/coperceive-models/github.com/o/r/{COMMIT}",
        f"/re\\sults/coperceive-models/github.com/o/r/{COMMIT}",
        f"-/results/coperceive-models/github.com/o/r/{COMMIT}",
        f"-results/coperceive-models/github.com/o/r/{COMMIT}",
        f"/re\u3000sults/coperceive-models/github.com/o/r/{COMMIT}",
    ],
)
def test_a_folder_that_is_not_a_clone_folder_is_refused(folder: str) -> None:
    with pytest.raises(CodeError, match="must be the clone folder that coperceive model clone"):
        clone_folder(folder)


def _plugin_copy(tmp_path: Path) -> Path:
    """The fake plugin, with a ``code_dir`` option that its manifest names as the code."""
    target = tmp_path / "plugin"
    shutil.copytree(FAKE.parent, target, ignore=shutil.ignore_patterns("__pycache__"))
    manifest = target / "model.yaml"
    payload = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    default = payload["models"]["default"]
    default["options"]["code_dir"] = {"type": "str", "default": "", "description": "clone"}
    default["code"] = {"option": "code_dir"}
    manifest.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    return manifest


def _scenes(tmp_path: Path) -> Path:
    root = tmp_path / "scenes"
    write_scene(replace(cooperative_scene(), scene_id="coop"), root / "coop")
    return root


def _model_run(tmp_path: Path, folder: Path, out: Path, *extra: str) -> list[str]:
    return [
        "model",
        "run",
        "--manifest",
        str(_plugin_copy(tmp_path)),
        "--model",
        "default",
        "--scenes",
        str(_scenes(tmp_path)),
        "--out",
        str(out),
        "--run-id",
        "r1",
        "--option",
        f"code_dir={folder}",
        *extra,
    ]


def test_a_run_from_a_clone_folder_takes_the_recorded_interpreter(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = _record(tmp_path, f"{sys.executable}\n")
    out = tmp_path / "predictions"
    main(_model_run(tmp_path, folder, out))
    err = capsys.readouterr().err
    assert f"interpreter: {sys.executable}, recorded with the clone {folder}" in err
    provenance = read_run_meta(out, "r1").provenance
    assert provenance is not None and provenance["plugin_python"] == sys.executable


def _named(node: object, name: str) -> list[dict[str, Any]]:
    """Every JSON object below ``node`` whose ``name`` is ``name``."""
    found: list[dict[str, Any]] = []
    if isinstance(node, dict):
        entry = cast(dict[str, Any], node)
        if entry.get("name") == name:
            found.append(entry)
        for value in entry.values():
            found.extend(_named(value, name))
    elif isinstance(node, list):
        for value in cast(list[object], node):
            found.extend(_named(value, name))
    return found


def _slurm(tmp_path: Path) -> list[str]:
    return [
        "--slurm",
        "--slurm-partition",
        "cpu",
        "--slurm-scratch-template",
        "/scratch/$USER/$SLURM_JOB_ID",
        "--slurm-logs",
        str(tmp_path / "logs"),
        "--slurm-results",
        str(tmp_path / "res"),
    ]


def _job_line(script: str) -> str:
    (line,) = [line for line in script.splitlines() if " -m coperceive model run " in line]
    return line


def test_the_slurm_job_and_its_job_spec_carry_the_recorded_interpreter(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = _record(tmp_path, f"{sys.executable}\n")
    out = tmp_path / "predictions"
    main(_model_run(tmp_path, folder, out, *_slurm(tmp_path)))
    line = _job_line(capsys.readouterr().out)
    assert line.endswith(f"--plugin-python {shell_quote(sys.executable)}"), line
    assert "--no-recorded-python" not in line
    job = json.loads((out / ".slurm" / "r1.job.json").read_text(encoding="utf-8"))
    assert [entry["kind"] for entry in _named(job, "plugin_python")] == ["interpreter"]


def test_a_job_planned_without_a_record_never_reads_one_at_job_time(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = _record(tmp_path, f"{sys.executable}\n")
    record = Path(f"{folder}.python")
    record.unlink()  # planned where no record exists (another machine, an older clone)
    out = tmp_path / "predictions"
    main(_model_run(tmp_path / "plan", folder, out, *_slurm(tmp_path)))
    line = _job_line(capsys.readouterr().out)
    assert line.endswith(" --no-recorded-python"), line
    assert "--plugin-python" not in line
    job = json.loads((out / ".slurm" / "r1.job.json").read_text(encoding="utf-8"))
    assert _named(job, "plugin_python") == []
    # A record that appears before the job starts changes nothing: the job's run line says
    # --no-recorded-python, so it runs the manifest's interpreter, as the job spec says.
    record.write_text(f"{sys.executable}\n", encoding="utf-8")
    record.chmod(0o644)
    in_job = tmp_path / "in-job"
    main(_model_run(tmp_path / "job", folder, in_job, "--no-recorded-python"))
    assert "recorded with the clone" not in capsys.readouterr().err
    provenance = read_run_meta(in_job, "r1").provenance
    assert provenance is not None and "plugin_python" not in provenance
    # Without the switch the same run takes the record, as a run planned here does.
    taken = tmp_path / "taken"
    main(_model_run(tmp_path / "local", folder, taken))
    assert "recorded with the clone" in capsys.readouterr().err
    provenance = read_run_meta(taken, "r1").provenance
    assert provenance is not None and provenance["plugin_python"] == sys.executable


def test_a_job_line_without_a_code_folder_is_unchanged(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "predictions"
    argv = _model_run(tmp_path, tmp_path, out, *_slurm(tmp_path))
    argv[argv.index(f"code_dir={tmp_path}")] = "code_dir="
    main(argv)
    line = _job_line(capsys.readouterr().out)
    assert "--no-recorded-python" not in line and "--plugin-python" not in line


def test_the_check_of_config_overrides_takes_the_recorded_interpreter_too(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    used = tmp_path / "used"
    wrapper = tmp_path / "python-of-the-clone"
    wrapper.write_text(
        f'#!/bin/sh\n: > {shell_quote(str(used))}\nexec {shell_quote(sys.executable)} "$@"\n',
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    folder = _record(tmp_path, f"{wrapper}\n")
    checkpoint = write_checkpoint(tmp_path / "model.zip")
    path = ["postprocess", "target_args", "score_threshold"]
    text = json.dumps([{"path": path, "value": 0.5}], separators=(",", ":"))
    argv = ["model", "overrides", "--manifest", str(copy_plugin_for_tests(tmp_path))]
    argv += ["--model", MODEL, "--json", f"--option=checkpoint={checkpoint}"]
    argv += [f"--option=code_dir={folder}", f"--option=config_overrides={text}"]
    main(argv)
    printed = capsys.readouterr()
    assert json.loads(printed.out)["overrides"] == [{"path": path, "base": 0.2, "value": 0.5}]
    assert f"interpreter: {wrapper}, recorded with the clone {folder}" in printed.err
    assert used.exists()


def test_a_given_interpreter_wins_and_a_bad_record_is_refused_before_anything_runs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = _record(tmp_path, "relative/python\n")
    out = tmp_path / "predictions"
    with pytest.raises(SystemExit) as caught:
        main(_model_run(tmp_path, folder, out))
    assert caught.value.code == 1
    err = capsys.readouterr().err
    assert "--option code_dir: The interpreter recorded beside the clone cannot be used" in err
    assert not out.exists()
    main(_model_run(tmp_path / "given", folder, out, "--plugin-python", sys.executable))
    assert "recorded with the clone" not in capsys.readouterr().err


def test_the_code_key_must_name_a_text_option(tmp_path: Path) -> None:
    manifest = _plugin_copy(tmp_path)
    payload = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    payload["models"]["default"]["code"] = {"option": "extra"}  # a bool option
    manifest.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    with pytest.raises(ModelSpecError, match="declares no str option 'extra'"):
        load_manifest(manifest)


def test_every_opencood_model_names_its_code_folder_option_and_passes_it_to_the_worker() -> None:
    manifest = load_manifest(MANIFEST)
    for key, spec in manifest.models.items():
        assert spec.code is not None and spec.code.option == "code_dir", key
        assert spec.options["code_build"].type == "bool", key
        assert spec.options["code_build"].default is False, key
    spec = select_model(manifest, MODEL)
    effective = {name: option.default for name, option in spec.options.items()}
    argv = render_argv(
        manifest,
        "batch",
        python=Path("/usr/bin/python"),
        plugin_dir=PLUGIN_DIR,
        work_dir=Path("/tmp/work"),
        model=MODEL,
        options={**effective, "code_dir": f"/r/coperceive-models/github.com/o/r/{COMMIT}"},
    )
    assert argv[argv.index("--code-dir") + 1] == f"/r/coperceive-models/github.com/o/r/{COMMIT}"


# -- the build step ---------------------------------------------------------------------------


def test_the_build_script_is_one_line_of_posix_shell_without_quotes_or_bangs() -> None:
    assert not any(character in BUILD_SCRIPT for character in "'!\n")
    checked = subprocess.run(["sh", "-n", "-c", BUILD_SCRIPT], capture_output=True, check=False)
    assert checked.returncode == 0, checked.stderr


def test_the_build_command_is_the_script_and_five_quoted_values() -> None:
    folder = f"/data/\u00e9quipe/runs/coperceive-models/github.com/o/r/{COMMIT}"
    plan = plan_build(folder, "toy/utils/setup.py", PYTHON)
    assert plan.build == folder + ".build"
    assert plan.command == (
        f"sh -c '{BUILD_SCRIPT}' sh '{folder}' '{folder}.build' {COMMIT} {PYTHON} "
        "toy/utils/setup.py"
    )
    # An interpreter with a quote or a non-ASCII letter is one quoted word.
    for python, quoted in (
        ("/opt/envs/mod\u00e8le/bin/python", "'/opt/envs/mod\u00e8le/bin/python'"),
        ("/opt/envs/it's/bin/python", "'/opt/envs/it'\\''s/bin/python'"),
    ):
        plan = plan_build(folder, "toy/utils/setup.py", python)
        assert plan.command.endswith(f" {COMMIT} {quoted} toy/utils/setup.py"), plan.command


@pytest.mark.parametrize(
    "setup",
    [
        "",
        "../setup.py",
        "/opt/setup.py",
        "-x/setup.py",
        "toy/../setup.py",
        "toy//setup.py",
        "toy/./setup.py",
        ".hidden/setup.py",
        "toy/setup.sh",
        "toy/set up.py",
        "toy/s\u00e9tup.py",
        "toy/$x.py",
        "toy/`x`.py",
        "toy/'x'.py",
        'toy/"x".py',
        "toy/x!.py",
        "toy/x\\y.py",
        "toy/setup.py/",
        "a" * 198 + ".py",
    ],
)
def test_a_setup_script_outside_the_clone_or_with_shell_characters_is_refused(
    setup: str,
) -> None:
    with pytest.raises(CodeError) as caught:
        plan_build(f"/r/coperceive-models/github.com/o/r/{COMMIT}", setup, PYTHON)
    assert str(caught.value) == BUILD_MESSAGES["setup"]


@pytest.mark.parametrize(
    "python",
    [
        "envs/bin/python",
        "-/opt/python",
        "/opt/my envs/python",
        "/opt/my\u3000envs/python",
        "/opt/$x/python",
        '/o"/python',
        "/o`/p",
        "/o\\/p",
        "/opt/env!x/python",
    ],
)
def test_a_build_interpreter_that_is_not_a_plain_full_path_is_refused(python: str) -> None:
    with pytest.raises(CodeError) as caught:
        plan_build(f"/r/coperceive-models/github.com/o/r/{COMMIT}", "toy/setup.py", python)
    assert str(caught.value) == codebase.MESSAGES["python"]


def test_the_build_takes_the_recorded_interpreter_and_needs_one(tmp_path: Path) -> None:
    folder = _record(tmp_path)
    assert plan_build(str(folder), "toy/setup.py", None).python == PYTHON
    Path(f"{folder}.python").write_text("\n", encoding="utf-8")
    with pytest.raises(CodeError) as caught:
        plan_build(str(folder), "toy/setup.py", None)
    assert str(caught.value) == BUILD_MESSAGES["build_python"]


def _build(
    folder: Path, mode: str = "ok", setup: str = "toy/setup.py"
) -> subprocess.CompletedProcess[str]:
    plan = plan_build(str(folder), setup, sys.executable)
    environment = {**os.environ, "STANDIN_MODE": mode, "STANDIN_CLONE": str(folder)}
    return subprocess.run(
        ["sh", "-c", plan.command],
        capture_output=True,
        text=True,
        timeout=120,
        env=environment,
        check=False,
    )


def _status(folder: Path) -> str:
    return _git(folder, "status", "--porcelain", "--untracked-files=all", "--ignored")


def test_the_build_runs_in_a_copy_and_leaves_the_clone_exactly_its_commit(
    tmp_path: Path,
) -> None:
    folder = _toy_clone(tmp_path)
    done = _build(folder)
    assert done.returncode == 0, done.stderr
    built = Path(f"{folder}.build") / "src" / "toy" / f"fast{SUFFIX}"
    assert done.stdout.splitlines() == [
        f"coperceive: compiled modules built in {folder}.build/src:",
        str(built),
        f"coperceive: {folder} is still exactly commit {folder.name}.",
    ]
    assert built.read_bytes() == b"named like a compiled module"
    assert not (Path(f"{folder}.build") / "src" / ".git").exists()
    assert _status(folder) == ""
    assert not (folder / "toy" / f"fast{SUFFIX}").exists()
    _codebase().check_clone(_codebase().from_options(str(folder), "toy"))
    for path in [Path(f"{folder}.build"), *Path(f"{folder}.build").rglob("*")]:
        assert path.lstat().st_mode & 0o022 == 0, path


@pytest.mark.parametrize(
    ("mode", "code", "text"),
    [
        ("fail", 11, "is still exactly commit"),
        ("none", 12, "the build made no compiled module"),
        ("intrude", 6, "has changed, added, deleted or ignored files (after the build)"),
        (
            "intrude-fail",
            6,
            "has changed, added, deleted or ignored files (after the failed build)",
        ),
    ],
)
def test_a_failed_or_empty_build_and_one_that_writes_into_the_clone_are_reported(
    tmp_path: Path, mode: str, code: int, text: str
) -> None:
    folder = _toy_clone(tmp_path)
    done = _build(folder, mode)
    assert done.returncode == code, done.stderr
    assert text in done.stderr
    # A failed build is reported as failed only when the clone is still exactly its commit.
    assert ("the build in" in done.stderr) is (mode == "fail")


def test_the_build_refuses_before_it_builds_anything(tmp_path: Path) -> None:
    folder = _toy_clone(tmp_path)
    missing = _build(folder, setup="toy/missing.py")
    assert missing.returncode == 10 and "has no setup script toy/missing.py" in missing.stderr
    assert not Path(f"{folder}.build").exists()
    Path(f"{folder}.build").mkdir()
    again = _build(folder)
    assert again.returncode == 13 and "exists already" in again.stderr
    assert list(Path(f"{folder}.build").iterdir()) == []
    Path(f"{folder}.build").rmdir()
    folder.chmod(stat.S_IMODE(folder.stat().st_mode) | stat.S_IWGRP)
    changeable = _build(folder)
    assert changeable.returncode == 8 and "(before the build)" in changeable.stderr
    assert not Path(f"{folder}.build").exists()


def _cli_build(folder: Path, *extra: str) -> list[str]:
    return ["model", "build", "--code-dir", str(folder), "--setup", "toy/setup.py", *extra]


def test_the_cli_prints_the_build_command_and_runs_it_only_with_run(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    folder = _toy_clone(tmp_path)
    main(_cli_build(folder, "--python", sys.executable))
    lines = capfd.readouterr().out.splitlines()
    plan = plan_build(str(folder), "toy/setup.py", sys.executable)
    assert lines[lines.index("command:") + 1] == plan.command
    assert f"build folder: {folder}.build" in lines
    assert lines[-1].startswith("Nothing was run. Add --run")
    assert not Path(f"{folder}.build").exists()
    main(_cli_build(folder, "--python", sys.executable, "--run"))
    assert "is still exactly commit" in capfd.readouterr().out
    with pytest.raises(SystemExit) as caught:
        main(_cli_build(folder, "--python", sys.executable, "--run"))
    assert caught.value.code == 13
    assert "The build command stopped with exit code 13" in capfd.readouterr().err


def test_the_cli_refuses_a_build_without_an_interpreter(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = _toy_clone(tmp_path)
    with pytest.raises(SystemExit) as caught:
        main(_cli_build(folder))
    assert caught.value.code == 1
    assert capsys.readouterr().err.strip() == BUILD_MESSAGES["build_python"]


# -- the plugin: build products, the build folder and its compiled modules -------------------


def test_a_clone_with_build_products_inside_it_is_refused_naming_them(
    tmp_path: Path, package: str
) -> None:
    folder = _toy_clone(tmp_path)
    (folder / "toy" / f"fast{SUFFIX}").write_bytes(b"built in place")
    _private(folder)
    with pytest.raises(_codebase().CodebaseError) as caught:
        _codebase().prepare(_codebase().from_options(str(folder), package), str(PLUGIN_DIR))
    message = str(caught.value)
    assert f"holds files a build writes ('toy/fast{SUFFIX}' first)" in message
    assert "coperceive model build --run" in message
    assert package not in sys.modules


def test_code_build_needs_a_code_folder() -> None:
    with pytest.raises(_codebase().CodebaseError, match="code_build=true needs --option code_dir"):
        _codebase().from_options("", "toy", True)


def _built(tmp_path: Path) -> tuple[Path, Any]:
    folder = _toy_clone(tmp_path)
    assert _build(folder).returncode == 0
    return folder, _codebase().from_options(str(folder), "toy", True)


@pytest.mark.parametrize("change", ["missing", "symbolic link", "group-writable file"])
def test_a_build_folder_that_is_missing_or_changeable_is_refused_before_any_import(
    tmp_path: Path, package: str, change: str
) -> None:
    folder, code = _built(tmp_path)
    build = Path(f"{folder}.build")
    if change == "missing":
        shutil.rmtree(build)
        expected = "there is no build folder"
    elif change == "symbolic link":
        build.rename(tmp_path / "moved")
        build.symlink_to(tmp_path / "moved")
        expected = "is not a real folder"
    else:
        built = build / "src" / "toy" / f"fast{SUFFIX}"
        built.chmod(stat.S_IMODE(built.stat().st_mode) | stat.S_IWGRP)
        expected = "is writable by the group or by others"
    with pytest.raises(_codebase().CodebaseError) as caught:
        _codebase().prepare(code, str(PLUGIN_DIR))
    assert expected in str(caught.value)
    assert package not in sys.modules


def test_the_finder_serves_only_compiled_modules_of_the_package_from_the_build(
    tmp_path: Path, package: str
) -> None:
    folder, code = _built(tmp_path)
    (Path(f"{folder}.build") / "src" / "toy" / "slow.py").write_text("", encoding="utf-8")
    finder = _codebase().BuiltModules("toy", _codebase().build_sources(code))
    spec = finder.find_spec("toy.fast")
    assert spec is not None and spec.origin == f"{folder}.build/src/toy/fast{SUFFIX}"
    assert isinstance(spec.loader, importlib.machinery.ExtensionFileLoader)
    assert finder.find_spec("toy.slow") is None  # Python source never comes from the build
    assert finder.find_spec("other.fast") is None
    assert finder.find_spec("toy") is None


def test_prepare_with_code_build_imports_from_the_clone_and_puts_the_finder_last(
    tmp_path: Path, package: str
) -> None:
    _, code = _built(tmp_path)
    location = _codebase().prepare(code, str(PLUGIN_DIR))
    assert location == f"{code.folder}/toy"
    finders = [type(finder).__name__ for finder in sys.meta_path]
    assert finders[-1] == "BuiltModules" and finders.count("BuiltModules") == 1
    _codebase().prepare(code, str(PLUGIN_DIR))  # a second configure: still one finder
    assert [type(finder).__name__ for finder in sys.meta_path].count("BuiltModules") == 1


def _loaded(name: str, path: str) -> None:
    module = types.ModuleType(name)
    module.__file__ = path
    sys.modules[name] = module


def test_only_compiled_modules_may_come_from_the_build_folder(tmp_path: Path, package: str) -> None:
    folder, code = _built(tmp_path)
    _codebase().prepare(code, str(PLUGIN_DIR))
    _loaded("toy.fast", f"{folder}.build/src/toy/fast{SUFFIX}")
    assert _codebase().check_modules(code) == 2  # toy and toy.fast
    assert _codebase().built_modules(code) == 1
    line = _codebase().describe(code, f"{folder}/toy", 2, 1)
    assert f"1 from that folder and 1 compiled from the build folder {folder}.build/src" in line
    without = _codebase().from_options(str(folder), "toy")
    with pytest.raises(_codebase().CodebaseError, match="toy.fast was imported from"):
        _codebase().check_modules(without)
    _loaded("toy.slow", f"{folder}.build/src/toy/slow.py")
    with pytest.raises(_codebase().CodebaseError, match="toy.slow was imported from"):
        _codebase().check_modules(code)


# -- the commit in hello and in run.json ------------------------------------------------------


def _hello(monkeypatch: pytest.MonkeyPatch, code_dir: str | None) -> dict[str, Any]:
    worker_module = load("worker")
    emitted: list[dict[str, Any]] = []
    monkeypatch.setattr(worker_module, "_emit", emitted.append)
    worker_module.Worker(MODEL, "", code_dir=code_dir).hello()
    (hello,) = emitted
    return hello


def test_hello_reports_the_checked_commit_of_the_code_folder(
    tmp_path: Path, package: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = _toy_clone(tmp_path)
    assert _hello(monkeypatch, str(folder))["code_commit"] == folder.name
    assert package not in sys.modules  # hello checks, it imports nothing
    assert _hello(monkeypatch, "")["code_commit"] is None
    assert "code_commit" not in _hello(monkeypatch, None)


def test_hello_reports_no_commit_for_a_folder_that_fails_the_check(
    tmp_path: Path,
    package: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    folder = _toy_clone(tmp_path)
    (folder / "toy" / "added.py").write_text("", encoding="utf-8")
    _private(folder)
    assert "code_commit" not in _hello(monkeypatch, str(folder))
    assert "code: the code folder was not taken at start: the code folder" in (
        capsys.readouterr().err
    )


def test_a_configure_that_names_another_code_folder_is_refused(
    tmp_path: Path, package: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = _make_clone(tmp_path, _files(package))
    worker, emitted = _configure(
        monkeypatch, tmp_path, {"code_dir": str(folder), "code_package": package}, code_dir=""
    )
    (message,) = _errors(emitted)
    assert "the worker was started for the code folder (none) but configure names" in message
    assert worker.engine is None and package not in sys.modules


def test_the_worker_imports_the_compiled_modules_with_code_build(
    tmp_path: Path,
    package: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    folder, _ = _built(tmp_path)
    options = {"code_dir": str(folder), "code_package": "toy", "code_build": True}
    worker, emitted = _configure(monkeypatch, tmp_path, options, code_dir=str(folder))
    assert _errors(emitted) == []
    assert worker.engine is not None
    assert type(sys.meta_path[-1]).__name__ == "BuiltModules"
    log = capsys.readouterr().err
    assert f"compiled from the build folder {folder}.build/src" in log


def _hello_line(**extra: object) -> bytes:
    message = {
        "type": "hello",
        "protocol": 1,
        "plugin": "fake",
        "version": "0.0.1",
        "models": ["default"],
        "capabilities": {"live": False, "cancel": False, "max_inflight": 1},
        "environment": {"checkpoint_md5": "0" * 32},
        "git_commit": None,
        **extra,
    }
    return (json.dumps(message) + "\n").encode("utf-8")


def test_the_protocol_reads_and_writes_the_code_commit() -> None:
    reported = decode(_hello_line(code_commit=COMMIT))
    assert isinstance(reported, Hello)
    assert reported.code_commit == COMMIT and reported.code_commit_reported
    assert json.loads(encode(reported))["code_commit"] == COMMIT
    environment_own = decode(_hello_line(code_commit=None))
    assert isinstance(environment_own, Hello)
    assert environment_own.code_commit is None and environment_own.code_commit_reported
    silent = decode(_hello_line())
    assert isinstance(silent, Hello) and not silent.code_commit_reported
    assert "code_commit" not in json.loads(encode(silent))


@pytest.mark.parametrize("value", [COMMIT[:12], COMMIT.upper(), 7, True, [COMMIT], ""])
def test_a_code_commit_that_is_not_a_full_commit_is_a_bad_message(value: object) -> None:
    with pytest.raises(ProtocolError, match="code_commit: expected null or a full commit"):
        decode(_hello_line(code_commit=value))


def _batch(tmp_path: Path, commit: str | None, *, force: bool = False) -> dict[str, object]:
    scenes = tmp_path / "scenes"
    if not scenes.exists():
        write_scene(replace(cooperative_scene(), scene_id="coop"), scenes / "coop")
    env = {"PATH": os.environ.get("PATH", "/usr/bin"), "HOME": str(tmp_path)}
    if commit is not None:
        env["FAKE_CODE_COMMIT"] = commit
    options = RunOptions(force=force)
    out = tmp_path / "predictions"
    # The child gets only allow-listed variables and the manifest's secrets: declare it one.
    # The child is the fake worker that reports it (worker.py stays as it is: see
    # code_commit_worker.py).
    payload = cast(dict[str, Any], yaml.safe_load(FAKE.read_text(encoding="utf-8")))
    payload["environment"]["secrets"] = ["FAKE_CODE_COMMIT"]
    payload["commands"]["batch"] = [
        "{python}",
        "{plugin_dir}/code_commit_worker.py",
        "--model",
        "{model}",
    ]
    run_batch(
        parse_manifest(payload, source=FAKE),
        scenes,
        out,
        "r1",
        options,
        created_utc="2026-12-25T00:00:00Z",
        parent_env=env,
    )
    provenance = read_run_meta(out, "r1").provenance
    assert provenance is not None
    return dict(provenance)


def test_run_json_records_the_code_commit_hello_reported(tmp_path: Path) -> None:
    assert _batch(tmp_path / "a", COMMIT)["code_commit"] == COMMIT
    environment_own = _batch(tmp_path / "b", "")
    assert "code_commit" in environment_own and environment_own["code_commit"] is None
    assert "code_commit" not in _batch(tmp_path / "c", None)


def test_a_run_served_from_the_cache_keeps_the_stored_code_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _batch(tmp_path, COMMIT)

    def no_child(*args: object, **kwargs: object) -> object:
        raise AssertionError("a cached run must not start a plugin process")

    monkeypatch.setattr(batch.PluginProcess, "start", no_child)
    again = _batch(tmp_path, None, force=True)
    assert again["cache_hits"] == 1 and again["code_commit"] == COMMIT
    stored = {"code_commit": COMMIT, "options": {"extra": True}}
    assert batch._restored_code_commit(stored, {"extra": False}) == {}
    assert batch._restored_code_commit(stored, {"extra": True}) == {"code_commit": COMMIT}
