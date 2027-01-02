# SPDX-License-Identifier: Apache-2.0
"""Plan parity: the app's Griffin job equals ``coperceive model run --slurm`` (ADR 0018).

For each case of ``tests/fixtures/plan_parity/cases.json`` the CLI renders its job script
with ``coperceive model run --slurm`` (never ``--submit``). The app's script is the file
``src-tauri/tests/plan_parity.rs`` holds the app to (``app/<case>.sbatch``). The two
WHOLE scripts are compared line by line: a line that is only in one of them must match
an entry of ``allowed_differences.json`` (with its reason); every app-side entry must
match in every case it applies to, so the app cannot drop a listed line, and so must a
CLI-side entry that names its cases (one for all cases must still match somewhere). The
run block (``set +e``, ``model run``, ``RC=$?``, ``set -e``, the exit echo),
environment.json, the work copy and the exit with the run's status are checked in place
on both sides, and so is the scratch setup before it (``set -euo pipefail``, the scratch
directory, its ``mkdir``, the EXIT ``trap``, ``TMPDIR`` and the work directory). A job
that loads no modules on either side (the case ``no_modules``) is the one place where
the module lines differ: the CLI writes its purge behind a test for ``module``, a ledger
row, and the app writes no module line. The one line that differs by design in both,
``model run``, is then parsed by the real ``build_parser()`` on both sides and compared
field by field, and the app's options go through the manifest's ``check_options``.

A case with an ``experiment`` is an experiment-derived plan: the CLI side is ``coperceive
experiment plan`` with the case's paths as bindings (``_experiment_args``), the app side the
experiment builder's mapping (``src-tauri/src/experiment_plan.rs``) of the same experiment
and bindings, then the same plan functions. An experiment case with a ``repair`` is planned
with ``model run --slurm`` instead (``_repair_args``): the experiment format has no field for
a repair, so ``experiment plan`` takes none.

The ``refusals`` of cases.json are inputs the app refuses: plan_parity.rs holds the
app to the exact message, and this file checks that ``model run --slurm`` takes the same
input (so the refusal stays a listed difference, not a silent one).

Python cannot run the app's renderer: ``src-tauri/tests/plan_parity.rs`` owns staleness.
It re-renders every case and compares the committed ``app/<case>.sbatch`` byte for byte,
so a change to what the app renders fails there (``cargo test`` in CI) until the renders
are rewritten with ``COPERCEIVE_UPDATE_PARITY=1``.

Nothing here submits a job or opens an SSH connection.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import difflib
import io
import json
import re
import shlex
import shutil
import subprocess
from collections.abc import Mapping
from importlib import metadata
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

import pytest
from coperceive.cli import build_parser, main
from coperceive.errors import CoperceiveError
from coperceive.evaluation.presets import get_preset
from coperceive.evaluation.scoring import config_sha256
from coperceive.model import Agent, AgentType
from coperceive.models import experiment_commands, registry, slurm
from coperceive.models.codebase import clone_target, register
from coperceive.models.commands import repair_selection, run_arguments
from coperceive.models.overrides import Diff, DiffRow, Override, canonical, parse
from coperceive.models.spec import check_options, load_manifest, select_model
from coperceive.robustness import repair as repair_methods
from coperceive.robustness.repair import (
    BEV_GRID_SEARCH,
    BevGridSearch,
    RepairInput,
    RepairOutput,
    activate,
)
from coperceive.robustness.spec import PerturbationSpec
from coperceive.store import read_scene, write_scene

from tests.test_eval_pipeline_dry_run import (
    _build_fixture,  # pyright: ignore[reportPrivateUsage]
)

REPO = Path(__file__).resolve().parents[1]
PARITY = REPO / "tests" / "fixtures" / "plan_parity"
CASES: dict[str, Any] = json.loads((PARITY / "cases.json").read_text(encoding="utf-8"))
LEDGER: dict[str, Any] = json.loads(
    (PARITY / "allowed_differences.json").read_text(encoding="utf-8")
)
GRIFFIN = REPO / "plugins" / "griffin" / "coperceive_griffin_model" / "model.yaml"
# No undecided row: every difference is decided and explained (ADR 0021).
KINDS = ("intended",)
UPDATE = (
    "COPERCEIVE_UPDATE_PARITY=1 cargo test --manifest-path src-tauri/Cargo.toml "
    "--test plan_parity, then review the diff"
)
# Each side's run block, in this order, then the work copy, then the exit with the
# run's status (the CLI exits at the end, the app before its own post-run checks).
# ``run_step`` is a function of the stop lines: it passes a stop on to the run.
RUN_BLOCK_BEFORE = ("set +e", "run_step \\")
RUN_BLOCK_AFTER = ("RC=$?", "set -e", 'echo "model run exit $RC"')
EXIT_WITH_RC = {"cli": 'exit "$RC"', "app": 'if [ "$RC" -ne 0 ]; then exit "$RC"; fi'}


def _argv_fields() -> set[str]:
    """Every field ``build_parser()`` gives a ``model run`` line: the whole parsed
    namespace is compared, except the fields ``allowed_differences.json`` lists with a
    reason (``argv_fields``)."""
    parsed = build_parser().parse_args(
        ["model", "run", "--scenes", "s", "--out", "o", "--run-id", "r"]
    )
    return set(vars(parsed))


def _case_names() -> list[str]:
    return [case["name"] for case in CASES["cases"]]


def _case(name: str) -> dict[str, Any]:
    return next(case for case in CASES["cases"] if case["name"] == name)


def _code_root(case: dict[str, Any]) -> str:
    """The case's code root: where the manifest lives and what PYTHONPATH names."""
    return case.get("code_root", CASES["code_root"])


def _under(tmp_path: Path, logical: str) -> Path:
    return tmp_path / logical.lstrip("/")


def _logical(text: str, tmp_path: Path, code_root: str | None = None) -> str:
    """This machine's paths back to the logical ones of cases.json."""
    for value in (str(tmp_path.resolve()), str(tmp_path)):
        text = text.replace(value, "")
    for value in (str(REPO.resolve()), str(REPO)):
        text = text.replace(value, code_root or CASES["code_root"])
    return text


def _cli_script(
    case: dict[str, Any],
    tmp_path: Path,
    *,
    with_ckpt_root: bool = True,
    asked: list[Any] | None = None,
) -> str:
    """The CLI's script for ``case`` with every path mapped back to its logical one.

    ``with_ckpt_root=False`` leaves out the required Griffin option, for the refusal test.
    """
    root = _under(tmp_path, case["root"])
    root.parent.mkdir(parents=True, exist_ok=True)
    scenes, raw, out = _build_fixture(root)
    if "extra_agent" in case:
        _add_agent(scenes, case["extra_agent"])
    profile = case["profile"]
    python = _under(tmp_path, case["python"])
    python.parent.mkdir(parents=True, exist_ok=True)
    python.write_text("", encoding="utf-8")
    # Every case's interpreter is a venv on this cluster's /software/python/<version>
    # base: the CLI reads its pyvenv.cfg here (slurm.py interpreter_module), the app over
    # its plan-time interpreter check (the Rust fake cluster answers with the same text).
    (python.parent.parent / "pyvenv.cfg").write_text(case["pyvenv_cfg"], encoding="utf-8")
    # A case with its own code_root: the CLI emits from there. The Griffin plugin is copied
    # to it and slurm.coperceive_root is patched to it, so a code root with a space reaches
    # the CLI's script as it reaches the app's. Every other case runs the real
    # coperceive_root (this checkout, mapped back to code_root by _logical), so the CLI's
    # own PYTHONPATH is checked end to end.
    patched: contextlib.AbstractContextManager[object] = contextlib.nullcontext()
    manifest_path = REPO / case.get(
        "manifest", "plugins/griffin/coperceive_griffin_model/model.yaml"
    )
    manifest = manifest_path
    if "code_root" in case:
        code = _under(tmp_path, case["code_root"])
        manifest = code / manifest_path.relative_to(REPO)
        if not manifest.is_file():
            shutil.copytree(manifest_path.parent, manifest.parent)
        patched = mock.patch.object(slurm, "coperceive_root", return_value=code)
    media = ["--media-root", str(raw)] if case.get("media_root", True) else []
    raw_args = [] if case.get("raw_root", True) is False else ["--raw-root", str(raw)]
    # Griffin's ckpt_root has no manifest default, so a Griffin case gives the worker one.
    # `"ckpt_root": false` is a model that does not declare it (OpenCOOD CoBEVT).
    if case.get("ckpt_root", True) is False or not with_ckpt_root:
        ckpt: list[str] = []
    else:
        ckpt_root = _under(tmp_path, case.get("ckpt_root", f"{case['root']}/ckpts"))
        ckpt = ["--option", f"ckpt_root={ckpt_root}"]
    checkpoint_args: list[str] = []
    checkpoint = case.get("checkpoint")
    if isinstance(checkpoint, str) and checkpoint:
        src = _under(tmp_path, checkpoint)
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_bytes(b"checkpoint\n")
        checkpoint_args = ["--option", f"checkpoint={src}"]
    extras = [*_model_code(case, tmp_path), *case.get("extras", [])]
    options = [word for extra in extras for word in ("--option", extra)]
    for row in case.get("path_options", []):
        there = _under(tmp_path, row["path"])
        if row["kind"] == "dir":
            there.mkdir(parents=True, exist_ok=True)
        else:
            there.write_text("{}", encoding="utf-8")
        options += ["--option", f"{row['name']}={there}"]
    protocol = case.get("eval_protocol")
    override: list[str] = []
    if "plugin_python" in case:
        # The override must exist and be executable where the job is planned.
        interpreter = _under(tmp_path, case["plugin_python"])
        interpreter.parent.mkdir(parents=True, exist_ok=True)
        interpreter.write_text("", encoding="utf-8")
        interpreter.chmod(0o755)
        override = ["--plugin-python", str(interpreter)]
    # The run's own GPU request and node features (the app's Advanced fields).
    own: dict[str, str] = case.get("slurm", {})
    resources = [
        word
        for flag, key in (("--slurm-gres", "gres"), ("--slurm-constraint", "constraint"))
        if key in own
        for word in (flag, own[key])
    ]
    paths = [*(ckpt if with_ckpt_root else []), *checkpoint_args]
    # `"options_first": true` gives the plain options before the path options, as a user may
    # type them (tests/test_repro_rerun_parity.py; no case of cases.json sets it).
    given = [*options, *paths] if case.get("options_first") else [*paths, *options]
    inputs = [*raw_args, *media, *given]
    args = [
        "model",
        "run",
        "--manifest",
        str(manifest),
        "--model",
        case["model"],
        *(["--protocol", str(protocol)] if protocol is not None else []),
        "--scenes",
        str(scenes),
        *inputs,
        *(["--evaluate"] if case.get("evaluate") else []),
        *(["--eval-preset", case["eval_preset"]] if "eval_preset" in case else []),
        # Feature capture (the app plan's capture_features and capture_max_bytes).
        *(["--capture-features"] if case.get("capture_features") else []),
        *(
            ["--capture-max-bytes", str(case["capture_max_bytes"])]
            if "capture_max_bytes" in case
            else []
        ),
        *override,
        "--out",
        str(out),
        "--run-id",
        CASES["run_id"],
        "--slurm",
        "--slurm-python",
        str(python),
        "--slurm-partition",
        profile["partition"],
        "--slurm-results",
        str(_under(tmp_path, profile["results_root"])),
        "--slurm-logs",
        str(_under(tmp_path, case["cli_logs"])),
        "--slurm-scratch-template",
        profile["scratch_template"],
        *resources,
    ]
    checked: contextlib.AbstractContextManager[object] = contextlib.nullcontext()
    methods: contextlib.AbstractContextManager[object] = contextlib.nullcontext()
    if "repair" in case:
        args += _repair_args(case)
        methods = _fixture_repair_installed()
    elif "experiment" in case:
        args = _experiment_args(case, tmp_path, args)
        # The plugin's check of config overrides reads the checkpoint's own config, which
        # the fixture's checkpoint does not have: it accepts them all over a base value of
        # 0 in a config of one fixed sha256, as the app's fake cluster does
        # (tests/test_config_overrides.py runs the check).
        rows = tuple(DiffRow(o.path, 0, o.value) for o in parse(case.get("config_overrides", "")))
        answer = Diff("config.yaml", "ab" * 32, rows)
        checked = mock.patch.object(experiment_commands, "config_diff", return_value=answer)
    captured = io.StringIO()
    with contextlib.redirect_stdout(captured), patched, checked as config_check, methods:
        main(args)
    if asked is not None and isinstance(config_check, mock.Mock):
        asked += [call.args for call in config_check.call_args_list]
    text = captured.getvalue()
    return _logical(text[text.index("#!/bin/bash") :], tmp_path, _code_root(case))


def _model_code(case: dict[str, Any], tmp_path: Path) -> list[str]:
    """The options of a case that runs a registered model codebase: its clone folder under the
    results folder, as ``coperceive model clone --run`` leaves it (empty here), with the
    interpreter the case says was recorded beside it."""
    code = case.get("code")
    if code is None:
        return []
    registration = register(code["url"], code["commit"], code["package"])
    results = _under(tmp_path, case["profile"]["results_root"])
    folder = Path(clone_target(registration, str(results)))
    folder.mkdir(parents=True)
    for above in folder.parents[:4]:
        above.chmod(0o700)  # what the record's check asks of the folders that hold it
    recorded = case["recorded_python"]
    if recorded is not None:
        interpreter = _under(tmp_path, recorded)
        interpreter.parent.mkdir(parents=True, exist_ok=True)
        # "missing" and "not_executable" are no case's own state: the refusal test sets them.
        state = case.get("recorded_state", "runs")
        if state != "missing":
            interpreter.write_text("", encoding="utf-8")
            interpreter.chmod(0o755 if state == "runs" else 0o644)
        record = Path(f"{folder}.python")
        record.write_text(f"{interpreter}\n", encoding="utf-8")
        record.chmod(0o600)
    build = ["code_build=true"] if code["build"] else []
    return [f"code_dir={folder}", f"code_package={code['package']}", *build]


class _FixtureRepair:
    """The repair method the parity cases name: as a package's, it may take any option."""

    name = "fixture-repair"
    version = "0"
    modalities: tuple[str, ...] = ()

    def check_options(self, options: Mapping[str, str]) -> dict[str, str]:
        return dict(options)

    def repair(self, frame: RepairInput, options: Mapping[str, str]) -> RepairOutput:
        return RepairOutput()


def _fixture_repair_installed() -> contextlib.AbstractContextManager[object]:
    """``fixture-repair`` as an installed package registers it (the ``coperceive.repairs``
    entry points), and no other package's method."""
    installed = {_FixtureRepair.name: SimpleNamespace(load=lambda: _FixtureRepair)}
    return mock.patch.object(repair_methods, "_entry_points", return_value=installed)


def _repair_words(repair: dict[str, Any]) -> list[str]:
    return [f"--repair={repair['name']}", *(f"--repair-option={o}" for o in repair["options"])]


def _repair_args(case: dict[str, Any]) -> list[str]:
    """What ``model run --slurm`` takes for an experiment case with a repair, besides its
    paths and resources: its config overrides as the last model option, scoring, the
    experiment's scenes, its fault spec and the repair."""
    scene_ids = case["experiment"]["split"]["scene_ids"]
    text = case.get("config_overrides")
    overrides = [] if text is None else [f"--option=config_overrides={text}"]
    words = ["--evaluate", "--scene-ids", ",".join(scene_ids), "--perturb", case["perturbation"]]
    return [*overrides, *words, *_repair_words(case["repair"])]


# The ``model run`` flags an experiment case gives ``experiment plan`` as bindings, by the
# job spec's names; the options that name a path are bindings too (``option-<name>``).
_BIND_FLAGS = {
    "--manifest": "manifest",
    "--scenes": "scenes",
    "--out": "out",
    "--raw-root": "raw",
    "--media-root": "media-1",
    "--plugin-python": "plugin_python",
    "--slurm-python": "python",
    "--slurm-logs": "logs",
    "--slurm-results": "results",
}
_PATH_OPTIONS = ("checkpoint", "ckpt_root", "code_dir")


def _experiment_args(case: dict[str, Any], tmp_path: Path, model_run: list[str]) -> list[str]:
    """``coperceive experiment plan`` for an experiment case: the case's experiment, with
    the paths and options of its ``model run`` command (``model_run``) as bindings and
    flags. The path options are bound in the order that command gives them (ckpt_root
    before the checkpoint), not the app's: ``experiment plan`` writes them in one fixed
    order whatever the binding order. The model, protocol, preset and scoring come from the
    experiment."""
    path = tmp_path / "experiment.json"
    path.write_text(json.dumps(case["experiment"]), encoding="utf-8")
    pairs = _flag_values(model_run)
    assert dict(pairs)["--model"] == case["experiment"]["model"]["key"], case["name"]
    binds = [f"--bind={_BIND_FLAGS[flag]}={value}" for flag, value in pairs if flag in _BIND_FLAGS]
    options = [value for flag, value in pairs if flag == "--option"]
    path_options = [option for option in options if option.partition("=")[0] in _PATH_OPTIONS]
    binds += [f"--bind=option-{option}" for option in path_options]
    rest = [f"--option={option}" for option in options if option not in path_options]
    slurm = [f"{flag}={value}" for flag, value in pairs if flag in _SLURM_FLAGS]
    return ["experiment", "plan", str(path), *binds, *rest, "--run-id", CASES["run_id"], *slurm]


def _flag_values(argv: list[str]) -> list[tuple[str, str]]:
    """``(flag, value)`` for every flag of a ``model run`` argument list that takes one."""
    pairs: list[tuple[str, str]] = []
    words = iter(argv)
    for word in words:
        if word.startswith("--") and word not in ("--slurm", "--evaluate"):
            pairs.append((word, next(words)))
    return pairs


_SLURM_FLAGS = (
    "--slurm-partition",
    "--slurm-scratch-template",
    "--slurm-gres",
    "--slurm-constraint",
)


def _add_agent(scenes: Path, agent_id: str) -> None:
    """A second agent in every fixture scene, after the ego vehicle, with the ego's pose
    times: the agent an experiment case's fault spec names."""
    for directory in sorted(path for path in scenes.iterdir() if path.is_dir()):
        scene = read_scene(directory)
        poses = scene.agents[0].poses
        agents = (*scene.agents, Agent(agent_id, AgentType.INFRASTRUCTURE, poses))
        write_scene(dataclasses.replace(scene, agents=agents), directory)


def _app_script(name: str) -> str:
    path = PARITY / "app" / f"{name}.sbatch"
    if not path.is_file():
        raise AssertionError(f"no app render for {name}: run the Rust test plan_parity first")
    return path.read_text(encoding="utf-8")


def _lines(text: str) -> list[str]:
    """The script's lines, a trailing ``  # comment`` dropped from command lines."""
    return [
        line if line.startswith("#") else re.sub(r"  # .*$", "", line) for line in text.splitlines()
    ]


def _one_sided_lines(cli: str, app: str) -> list[tuple[str, str]]:
    """``(side, line)`` for every line only the CLI's or only the app's script has."""
    a, b = _lines(cli), _lines(app)
    found: list[tuple[str, str]] = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag in ("replace", "delete"):
            found += [("cli", line) for line in a[i1:i2]]
        if tag in ("replace", "insert"):
            found += [("app", line) for line in b[j1:j2]]
    return found


def _entry_matches(entry: dict[str, Any], side: str, line: str) -> bool:
    return entry["side"] in (side, "both") and re.fullmatch(entry["match"], line) is not None


def _applies(entry: dict[str, Any], name: str) -> bool:
    return name in entry.get("cases", _case_names())


def _run_block(text: str, side: str) -> None:
    """The stop lines and the run block are whole and in order, then the work copy,
    environment.json and the exit with the run's status: a job that drops ``set +e`` dies
    before its logs come home, one without ``RC=$?`` dies under ``set -u``, one without the
    exit line reports success for a failed run."""
    lines = text.splitlines()
    (run,) = [i for i, line in enumerate(lines) if _RUN_LINE.match(line)]
    assert tuple(lines[run - 2 : run]) == RUN_BLOCK_BEFORE, (side, lines[run - 2 : run])
    stop = lines.index(slurm.STOP_LINES[0])
    assert tuple(lines[stop : run - 3]) == slurm.STOP_LINES, (side, lines[stop : run - 3])
    assert tuple(lines[run + 1 : run + 4]) == RUN_BLOCK_AFTER, (side, lines[run + 1 : run + 4])
    (work,) = [i for i, line in enumerate(lines) if line == _work_copy_line(text)]
    exits = [i for i, line in enumerate(lines) if line == EXIT_WITH_RC[side]]
    assert len(exits) == 1, (side, EXIT_WITH_RC[side], exits)
    assert run + 3 < work < exits[0], (side, run, work, exits)
    (capture,) = [i for i, line in enumerate(lines) if line.endswith("<<'PY' || true")]
    assert run + 3 < capture < exits[0], (side, "environment.json after the run", capture)
    assert lines.count("set +e") == 1 and lines.count("set -e") == 1, side


# The scratch steps both sides take before ``module purge``, in this order. Each side's
# other lines there (the CLI's RUN_ID and staging folders, the app's OUT_DIR) are one-sided
# lines of allowed_differences.json.
#
# A job that loads no modules has no ``module purge`` line: the CLI then writes the purge
# behind a test for ``module`` (PURGE_IF_PRESENT, the cli-side ledger row module_purge) and
# the app writes no module line at all. Its scratch setup ends at the PYTHONPATH export both
# sides write next.
PURGE_IF_PRESENT = slurm.MODULE_PURGE_IF_PRESENT[-1]
SCRATCH_STEPS = (
    ("strict", "set -euo pipefail"),
    ("scratch", None),
    ("mkdir", "<SCRATCH>"),
    ("trap", "rm -rf <SCRATCH>", "EXIT"),
    ("tmpdir", "<SCRATCH>/tmp"),
    ("mkdir", "$TMPDIR"),
    ("mkdir", "<SCRATCH>/work"),
)


def _scratch_setup(text: str, side: str) -> list[tuple[str, ...]]:
    """The scratch steps of ``text`` from ``set -euo pipefail`` to ``module purge`` (in a
    job that loads no modules: to the PYTHONPATH export, see ``_setup_end``), with
    the side's scratch variable written ``<SCRATCH>``. ``set -euo pipefail`` must be the
    first command after the ``#SBATCH`` header. Up to the EXIT trap only the scratch
    assignment, its ``mkdir`` and a plain assignment of a literal word (the CLI's
    ``RUN_ID=<id>``, which runs nothing) may come: any other command there would run
    before the trap, so scratch would be left behind if it failed. After the trap, until
    ``module purge``, TMPDIR and the work folder are checked in order; each side's other
    lines there are one-sided ledger rows. A job without strict mode first runs on past a
    failed step."""
    lines = text.splitlines()
    end = _setup_end(lines, side)
    commands = [line for line in lines[:end] if line.strip() and not line.startswith("#")]
    assert commands and commands[0] == "set -euo pipefail", (side, "first command", commands[:1])
    variable = ""
    trapped = False
    steps: list[tuple[str, ...]] = [("strict", commands[0])]
    for line in commands[1:]:
        assigned = re.fullmatch(r"(SCRATCH|SCRATCH_DIR)=(.*)", line)
        if assigned and not variable:
            variable = assigned.group(1)
            steps.append(("scratch", shlex.split(assigned.group(2))[0]))
            continue
        words = shlex.split(line.replace(f"${variable}", "<SCRATCH>")) if variable else []
        if words[:1] == ["mkdir"]:
            # -p, the app's -m 0700 and -- are options; the folders are what matter.
            paths = [w for w in words[1:] if w not in ("-p", "-m", "0700", "--")]
            if not trapped:
                assert paths == ["<SCRATCH>"], (side, "before the EXIT trap", line)
            steps += [("mkdir", path) for path in paths if path in _SHARED_MKDIRS]
        elif words[:1] == ["trap"]:
            removed = [w for w in shlex.split(words[1]) if w != "--"]
            steps.append(("trap", " ".join(removed), *words[2:]))
            trapped = True
        elif words[:2] == ["export", "TMPDIR=<SCRATCH>/tmp"]:
            steps.append(("tmpdir", "<SCRATCH>/tmp"))
        elif not trapped:
            assert re.fullmatch(r"[A-Z_][A-Z0-9_]*=[A-Za-z0-9._/-]+", line), (
                side,
                "before the EXIT trap",
                line,
            )
    template = next((step[1] for step in steps if step[0] == "scratch"), None)
    expected = [("scratch", template) if step[0] == "scratch" else step for step in SCRATCH_STEPS]
    assert steps == expected, (side, steps)
    return steps


_SHARED_MKDIRS = ("<SCRATCH>", "$TMPDIR", "<SCRATCH>/work")


def _setup_end(lines: list[str], side: str) -> int:
    """Where the scratch setup of a script ends: its ``module purge`` line. A job that
    loads no modules has none, and then no ``module load`` either: its setup ends at the
    PYTHONPATH export, and the only module line before that is the CLI's guarded purge
    (once, on the CLI's side only)."""
    if "module purge" in lines:
        return lines.index("module purge")
    (end,) = [i for i, line in enumerate(lines) if line.startswith("export PYTHONPATH=")]
    module_lines = [line for line in lines[:end] if "module" in line and not line.startswith("#")]
    assert module_lines == ([PURGE_IF_PRESENT] if side == "cli" else []), (side, module_lines)
    assert not any(line.startswith("module ") for line in lines), (side, "a module line")
    return end


def _work_copy_line(text: str) -> str:
    (line,) = [
        line
        for line in text.splitlines()
        if line.startswith("rsync -a ") and "--prune-empty-dirs" in line and "/work/" in line
    ]
    return line


_RUN_LINE = re.compile(r"^\S+( -m coperceive|/coperceive) model run ")


def _run_line(text: str) -> str:
    (line,) = [line for line in text.splitlines() if _RUN_LINE.match(line)]
    return line


def _parse(line: str, runtime: dict[str, str]) -> tuple[str, str, argparse.Namespace]:
    """``(program, interpreter, namespace)`` of a ``model run`` line: ``<python> -m
    coperceive`` or the console script ``<bin>/coperceive``, whose interpreter is the
    ``python`` beside it (the one its pip-written shebang names)."""
    words = shlex.split(line)
    if words[1:3] == ["-m", "coperceive"]:
        program, python, rest = " ".join(words[:3]), words[0], words[3:]
    else:
        assert words[0].endswith("/coperceive"), words[:1]
        program, python, rest = words[0], words[0].removesuffix("coperceive") + "python", words[1:]

    def apply(word: str) -> str:
        if word in runtime:
            return runtime[word]
        for key in sorted(runtime, key=len, reverse=True):
            if key in word:
                return word.replace(key, runtime[key])
        return word

    argv = [apply(word) for word in rest]
    errors = io.StringIO()
    try:
        with contextlib.redirect_stderr(errors):
            return program, python, build_parser().parse_args(argv)
    except SystemExit:
        raise AssertionError(f"model run rejects this line: {errors.getvalue()}") from None


@pytest.mark.parametrize("name", _case_names())
def test_the_app_and_the_cli_write_the_same_griffin_job(name: str, tmp_path: Path) -> None:
    case = _case(name)
    cli, app = _cli_script(case, tmp_path), _app_script(name)

    # 1. The whole scripts: every one-sided line is a listed, explained difference, and
    # every app-side (or both-side) entry that applies to this case still matches one:
    # the app cannot drop a line the ledger lists for it.
    entries: list[dict[str, Any]] = [e for e in LEDGER["lines"] if _applies(e, name)]
    one_sided = _one_sided_lines(cli, app)
    unlisted = [
        f"  {side}: {line}"
        for side, line in one_sided
        if not any(_entry_matches(entry, side, line) for entry in entries)
    ]
    assert not unlisted, f"case {name}: lines not in allowed_differences.json:\n" + "\n".join(
        unlisted
    )
    missing = [
        f"  {entry['side']}: {entry['match']}"
        for entry in entries
        if entry["side"] in ("app", "both")
        and not any(_entry_matches(entry, side, line) for side, line in one_sided)
    ]
    assert not missing, f"case {name}: the app no longer writes these listed lines:\n" + (
        "\n".join(missing)
    )

    # The model needs a GPU (gpu: true): both sides request exactly gpu:1 and leave the
    # type to the manifest's --constraint, unless the case sets the run's own request
    # (`slurm`): then both write exactly that request and those node features. Both record
    # environment.json with the interpreter that runs the model, after the run, in the
    # block checked in place.
    python = case["python"]
    own: dict[str, str] = case.get("slurm", {})
    gres = [f"#SBATCH --gres={own.get('gres', 'gpu:1')}"]
    constraints = {
        side: re.findall(r"^#SBATCH --constraint=.*$", text, re.MULTILINE)
        for side, text in (("cli", cli), ("app", app))
    }
    assert constraints["cli"] == constraints["app"], (name, constraints)
    if "constraint" in own:
        assert constraints["cli"] == [f'#SBATCH --constraint="{own["constraint"]}"'], name
    for side, text in (("cli", cli), ("app", app)):
        assert re.findall(r"^#SBATCH --gres=.*$", text, re.MULTILINE) == gres, (name, side)
        (capture,) = [line for line in text.splitlines() if line.endswith("<<'PY' || true")]
        assert capture.split()[0] == python, (name, side, capture)
        _run_block(text, side)
    # Both sides load modules or neither does (the module lines themselves are no ledger
    # rows, so the line comparison above holds them equal). When neither does, the CLI's
    # guarded purge is its one listed line and the app has none (_setup_end checks that).
    loads = {
        side: "module purge" in text.splitlines() for side, text in (("cli", cli), ("app", app))
    }
    assert loads["cli"] == loads["app"], (name, loads)
    assert loads["cli"] == (name != "no_modules"), (name, loads)
    # The scratch setup before anything runs: the same steps, in the same order, on the
    # profile's scratch template (the ledger excuses only the variable's name and the
    # app's 0700 mode; ADR 0021, "Scratch setup").
    setup = {side: _scratch_setup(text, side) for side, text in (("cli", cli), ("app", app))}
    assert setup["cli"] == setup["app"], (name, setup)
    assert ("scratch", case["profile"]["scratch_template"]) in setup["cli"], (name, setup)

    # 2. The model run line, field by field, with the CLI's staged copies mapped back.
    root = case["root"]
    staged = {
        "$SCRATCH/scenes": f"{root}/scenes",
        "$SCRATCH/raw": f"{root}/raw",
        "$SCRATCH/out": "<SCRATCH>/out",
        "$SCRATCH/work": "<SCRATCH>/work",
        "$STAGING": "0",
    }
    checkpoint = case.get("checkpoint")
    if isinstance(checkpoint, str) and checkpoint:
        staged[f"$SCRATCH/checkpoints/checkpoint/{Path(checkpoint).name}"] = checkpoint
    _, py_cli, ns_cli = _parse(_run_line(cli), staged)
    program, py_app, ns_app = _parse(_run_line(app), {"$SCRATCH_DIR/work": "<SCRATCH>/work"})
    assert py_app == py_cli == case["python"]
    assert program == " ".join(case["profile"]["coperceive_command"]), program
    allowed: dict[str, str] = LEDGER["argv_fields"]
    cli_fields: dict[str, object] = vars(ns_cli)
    app_fields: dict[str, object] = vars(ns_app)
    # Both lines are `model run` itself (the same subcommand, so the same fields), and
    # every field the ledger excuses really differs: an allowance that is no longer needed
    # must be removed, so it cannot hide a later difference.
    for ns in (ns_cli, ns_app):
        assert (ns.command, ns.model_command, ns.slurm, ns.submit) == ("model", "run", False, False)
    assert set(cli_fields) == set(app_fields), set(cli_fields) ^ set(app_fields)
    fields = set(cli_fields)
    for field in allowed:
        assert app_fields[field] != cli_fields[field], (name, field, "no longer differs")
    for field in sorted(fields - set(allowed)):
        assert app_fields.get(field) == cli_fields.get(field), (
            name,
            field,
            app_fields.get(field),
            cli_fields.get(field),
        )
    # The work directory comes home through the same rsync filter (work_copy_filter).
    filters = [
        [word for word in shlex.split(line) if word.startswith(("--include=", "--exclude="))]
        + [word for word in shlex.split(line) if word == "--prune-empty-dirs"]
        for line in (_work_copy_line(cli), _work_copy_line(app))
    ]
    assert filters[0] == filters[1] and filters[0], (name, filters)
    manifest = load_manifest(Path(str(ns_app.manifest).replace(_code_root(case), str(REPO))))
    given = dict(option.split("=", 1) for option in ns_app.option)
    check_options(select_model(manifest, ns_app.model), given)

    # 3. Both are valid shell.
    if shutil.which("bash") is not None:
        for side, text in (("cli", cli), ("app", app)):
            done = subprocess.run(["bash", "-n", "-c", text], capture_output=True, text=True)
            assert done.returncode == 0, (name, side, done.stderr)


def test_the_cli_refuses_a_missing_required_ckpt_root_before_writing_a_script(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Griffin's ckpt_root has no default. ``model run --slurm`` must stop at the option
    check, name the parameter, and write no sbatch (no submission is ever reached)."""
    with pytest.raises(SystemExit):
        _cli_script(_case("base"), tmp_path, with_ckpt_root=False)
    assert "ckpt_root" in capsys.readouterr().err
    assert not list(tmp_path.rglob("*.sbatch"))


@pytest.mark.parametrize(
    ("before", "inserted"),
    [
        ("set -euo pipefail\n", 'cd "$HOME"\n'),
        ("trap 'rm -rf", 'cp -r /data "$SCRATCH_DIR"\n'),
        ("trap 'rm -rf", 'echo "$(hostname)"\n'),
    ],
    ids=["before_strict_mode", "copy_before_the_trap", "echo_before_the_trap"],
)
def test_the_scratch_check_refuses_a_command_ahead_of_strict_mode_or_the_trap(
    before: str, inserted: str
) -> None:
    """``_scratch_setup`` does not only pick out the lines it knows: a command ahead of
    ``set -euo pipefail``, or between the scratch folder and its EXIT trap, fails it."""
    text = _app_script("base")
    _scratch_setup(text, "app")
    mutated = text.replace(before, inserted + before, 1)
    assert mutated != text
    with pytest.raises(AssertionError, match="first command|before the EXIT trap"):
        _scratch_setup(mutated, "app")


def test_the_cli_exports_the_checkout_that_emits_the_job() -> None:
    """The cases without their own code_root rely on the real ``coperceive_root`` being
    this checkout (mapped back to ``code_root``); a root one folder off would otherwise be
    mapped wrongly and only show up as a PYTHONPATH difference."""
    assert slurm.coperceive_root() == REPO.resolve()


def test_every_allowed_difference_still_occurs_and_says_why(tmp_path: Path) -> None:
    pairs = {
        name: _one_sided_lines(_cli_script(_case(name), tmp_path / name), _app_script(name))
        for name in _case_names()
    }
    for entry in LEDGER["lines"]:
        assert entry["kind"] in KINDS, entry
        assert entry["side"] in ("cli", "app", "both"), entry
        assert entry["why"].strip() and entry["cite"].strip(), entry
        assert set(entry.get("cases", [])) <= set(_case_names()), entry
        # One line per entry: an alternation would let the app drop one of its lines.
        assert "|" not in re.sub(r"\\\||\[[^]]*\]", "", entry["match"]), entry["match"]
        cases = [name for name in _case_names() if _applies(entry, name)]
        found = [
            name
            for name in cases
            if any(_entry_matches(entry, side, line) for side, line in pairs[name])
        ]
        assert found, f"no longer different, remove it from allowed_differences.json: {entry}"
        # An entry that names its cases names only those whose scripts really differ in it.
        if entry["side"] in ("app", "both") or "cases" in entry:
            assert found == cases, (entry["match"], "missing in", set(cases) - set(found))
    for field, why in LEDGER["argv_fields"].items():
        assert field in _argv_fields() and why.strip(), field


def test_every_case_has_a_committed_app_render() -> None:
    """Staleness is plan_parity.rs's (it compares each render byte for byte); here, only
    that the committed renders are exactly the cases."""
    renders = {path.stem for path in (PARITY / "app").glob("*.sbatch")}
    assert renders == set(_case_names()), (renders ^ set(_case_names()), UPDATE)


def test_the_app_reads_what_model_list_json_prints_for_griffin(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """``model_list.json`` (the Rust fake cluster's answer) is the CLI's real output."""

    class _Griffin:
        name = "griffin"
        group = "coperceive.models"
        value = "coperceive_griffin_model:MANIFEST"

        def load(self) -> object:
            return GRIFFIN

    def entry_points(**_kwargs: object) -> list[_Griffin]:
        return [_Griffin()]

    monkeypatch.setattr(metadata, "entry_points", entry_points)
    registry.clear_cache()
    main(["model", "list", "--json"])
    registry.clear_cache()
    printed = json.loads(_logical(capsys.readouterr().out, Path("/nonexistent")))
    committed = json.loads((PARITY / CASES["model_list"]).read_text(encoding="utf-8"))
    assert printed == committed


def test_the_app_reads_what_model_list_json_prints_for_opencood(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """``model_list_no_raw.json`` is the CLI's listing of the OpenCOOD plugin, including
    ``raw_inputs: false`` for CoBEVT (its manifest declares no ``inputs.raw``)."""

    class _OpenCOOD:
        name = "opencood"
        group = "coperceive.models"
        value = "coperceive_opencood_model:MANIFEST"

        def load(self) -> object:
            return REPO / "plugins/opencood/coperceive_opencood_model/model.yaml"

    def entry_points(**_kwargs: object) -> list[_OpenCOOD]:
        return [_OpenCOOD()]

    monkeypatch.setattr(metadata, "entry_points", entry_points)
    registry.clear_cache()
    main(["model", "list", "--json"])
    registry.clear_cache()
    printed = json.loads(_logical(capsys.readouterr().out, Path("/nonexistent")))
    committed = json.loads((PARITY / "model_list_no_raw.json").read_text(encoding="utf-8"))
    assert printed == committed
    assert printed["plugins"][0]["models"]["cobevt-lidar-v2xset"]["raw_inputs"] is False


def _refusal_names() -> list[str]:
    return [case["name"] for case in CASES["refusals"]]


@pytest.mark.parametrize("name", _refusal_names())
def test_the_cli_takes_each_input_the_app_refuses(name: str, tmp_path: Path) -> None:
    """plan_parity.rs holds the app to the refusal's exact message; here, ``model run
    --slurm`` takes the same input and writes a valid script, so the refusal is a real,
    listed difference and not a gap in the harness."""
    (case,) = [case for case in CASES["refusals"] if case["name"] == name]
    assert name not in _case_names(), name
    assert not (PARITY / "app" / f"{name}.sbatch").exists(), name
    for key in ("refused", "why", "cite"):
        assert case[key].strip(), (name, key)
    cli = _cli_script(case, tmp_path)
    _, _, ns = _parse(_run_line(cli), {"$STAGING": "0"})
    media = [] if case.get("media_root", True) is False else [f"{case['root']}/raw"]
    assert ns.media_root == media, (name, ns.media_root)
    if shutil.which("bash") is not None:
        done = subprocess.run(["bash", "-n", "-c", cli], capture_output=True, text=True)
        assert done.returncode == 0, (name, done.stderr)


# The scoring step's lines both jobs write word for word (the CLI's ``evaluate_lines``,
# the app's ``job_submit::evaluate_lines``): the guard's shape, the indented strict-mode
# toggles that keep ``_run_block``'s counts, and the combined exit code.
SCORING_SHARED = (
    "EVAL_RC=0",
    'if [ -n "$STOPPED" ]; then',
    '  echo "eval run skipped: the job was asked to stop; submit it again to go on" >&2',
    "  EVAL_RC=1",
    "  set +e",
    "  run_step \\",
    "  EVAL_RC=$?",
    "  set -e",
    '  echo "eval run exit $EVAL_RC"',
    "else",
    "  EVAL_RC=1",
    "fi",
    'if [ "$RC" -eq 0 ] && [ "$EVAL_RC" -ne 0 ]; then RC=5; fi',
)


def _scoring_block(scored: str, base: str) -> tuple[list[str], str]:
    """The lines ``scored`` adds to ``base`` (one inserted block) and the line after it."""
    a, b = _lines(scored), _lines(base)
    opcodes = difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes()
    changed = [op for op in opcodes if op[0] != "equal"]
    assert [op[0] for op in changed] == ["delete"], changed  # lines only the scored job has
    (_, i1, i2, _, _) = changed[0]
    return a[i1:i2], a[i2]


def test_both_jobs_score_after_the_run_and_change_nothing_else(tmp_path: Path) -> None:
    """``evaluate_after_run``: each side's job is its base case's plus one scoring block
    after the run's copy home (CLI) or work copy (app), ending with the ``RC=5`` line
    right before the side's exit; the run line is the base case's, word for word."""
    case = _case("evaluate_after_run")
    assert case["evaluate"] is True
    assert "evaluate_after_run" not in [c["name"] for c in CASES.get("pending_app", [])]
    assert "evaluate_after_run" not in [e["case"] for e in LEDGER["pending_app_cases"]]
    sides = {
        "cli": (
            _cli_script(case, tmp_path / "evaluate"),
            _cli_script(_case("base"), tmp_path / "base"),
        ),
        "app": (_app_script("evaluate_after_run"), _app_script("base")),
    }
    after = {"cli": 'echo "done:"', "app": EXIT_WITH_RC["app"]}
    blocks: dict[str, list[str]] = {}
    for side, (scored, base) in sides.items():
        assert _run_line(scored) == _run_line(base), side
        block, following = _scoring_block(scored, base)
        assert block[0] == "" and block[-1] == SCORING_SHARED[-1], (side, block)
        assert following.startswith(after[side]), (side, following)
        for line in SCORING_SHARED:
            assert block.count(line) == SCORING_SHARED.count(line), (side, line)
        blocks[side] = block
    # The scoring lines: ``eval run`` on the run, its scenes and its predictions.
    cli_score, app_score = (
        next(line for line in blocks[side] if " -m coperceive eval run " in line)
        for side in ("cli", "app")
    )
    assert '"$RUN_ID" --root "$SCRATCH/scenes" --predictions "$SCRATCH/out"' in cli_score
    assert app_score.split()[1:3] == ["-m", "coperceive"], app_score
    assert app_score.split()[3:] == [
        "eval",
        "run",
        CASES["run_id"],
        "--root",
        f"{case['root']}/scenes",
        "--predictions",
        '"$OUT_DIR"',
    ], app_score
    assert cli_score.split()[0] == app_score.split()[0] == case["python"]


def test_both_jobs_pass_the_evaluation_preset_to_the_scoring_step_and_change_nothing_else(
    tmp_path: Path,
) -> None:
    """``evaluate_with_preset``: the CLI's and the app's scripts each differ from their
    ``evaluate_after_run`` script by one line, the scoring step, which ends with ``--preset
    <id>`` on both sides. The run line is the same line, and a job without a preset is the
    job it was (the other cases' committed renders are unchanged)."""
    case = _case("evaluate_with_preset")
    preset = case["eval_preset"]
    assert case["evaluate"] is True and preset
    assert "evaluate_with_preset" not in [e["case"] for e in LEDGER["pending_app_cases"]]
    scored = _case("evaluate_after_run")
    expected = {**scored, "name": case["name"], "about": case["about"], "eval_preset": preset}
    assert case == expected
    sides = {
        "cli": (_cli_script(case, tmp_path / "preset"), _cli_script(scored, tmp_path / "scored")),
        "app": (_app_script("evaluate_with_preset"), _app_script("evaluate_after_run")),
    }
    for side, (with_preset, without) in sides.items():
        assert _run_line(with_preset) == _run_line(without), side
        assert "preset" not in without, side
        pairs = zip(with_preset.splitlines(), without.splitlines(), strict=True)
        differing = [(a, b) for a, b in pairs if a != b]
        assert len(differing) == 1, (side, differing)
        ((line, scored_line),) = differing
        assert " -m coperceive eval run " in scored_line, (side, scored_line)
        assert line == f"{scored_line} --preset {preset}", (side, line)


def test_a_job_with_a_preset_and_its_own_request_differs_in_the_header_alone(
    tmp_path: Path,
) -> None:
    """``evaluate_with_preset_own_request``: a run scored under an evaluation preset that
    also sets its own GPU request and node features. On each side the job is the
    ``evaluate_with_preset`` job from ``set -euo pipefail`` on, line for line: the request,
    the node features and the comment that says they are the run's own are header lines.
    The module guard stays right before ``module purge``, the run line comes after it, and
    the scoring line after that still ends with ``--preset <id>``."""
    case = _case("evaluate_with_preset_own_request")
    scored = _case("evaluate_with_preset")
    own: dict[str, str] = case["slurm"]
    assert set(own) == {"gres", "constraint"} and "slurm" not in scored
    assert case["evaluate"] is True and case["eval_preset"] == scored["eval_preset"]
    sides = {
        "cli": (_cli_script(case, tmp_path / "own"), _cli_script(scored, tmp_path / "preset")),
        "app": (_app_script(case["name"]), _app_script(scored["name"])),
    }
    guard = list(slurm.MODULE_GUARD)
    for side, (with_own, without) in sides.items():
        lines, plain = with_own.splitlines(), without.splitlines()
        start = lines.index("set -euo pipefail")
        assert lines[start:] == plain[plain.index("set -euo pipefail") :], side
        header = lines[:start]
        assert f"#SBATCH --gres={own['gres']}" in header, (side, header)
        assert f'#SBATCH --constraint="{own["constraint"]}"' in header, (side, header)
        first_sbatch = next(i for i, line in enumerate(header) if line.startswith("#SBATCH "))
        noted = [i for i, line in enumerate(header) if "this run's own request" in line]
        assert noted and max(noted) < first_sbatch, (side, header)
        assert "this run's own request" not in without, side
        purge = lines.index("module purge")
        assert lines[purge - len(guard) : purge] == guard, side
        run = lines.index(_run_line(with_own))
        (score,) = [i for i, line in enumerate(lines) if " -m coperceive eval run " in line]
        assert start < purge < run < score, (side, start, purge, run, score)
        assert lines[score].endswith(f" --preset {case['eval_preset']}"), (side, lines[score])


def test_both_sides_pass_the_plugin_interpreter_last_and_change_nothing_else(
    tmp_path: Path,
) -> None:
    """``plugin_python_override``: the CLI's and the app's scripts each differ from their
    base case's only by ``--plugin-python <path>`` at the end of the run line, the path
    exactly as given (the field-by-field comparison above checks the two lines agree)."""
    case = _case("plugin_python_override")
    assert "plugin_python_override" not in [c["name"] for c in CASES.get("pending_app", [])]
    assert "plugin_python_override" not in [e["case"] for e in LEDGER["pending_app_cases"]]
    sides = {
        "cli": (
            _cli_script(case, tmp_path / "override"),
            _cli_script(_case("base"), tmp_path / "base"),
        ),
        "app": (_app_script("plugin_python_override"), _app_script("base")),
    }
    for side, (override, base) in sides.items():
        runtime = {"$STAGING": "0"} if side == "cli" else {}
        _, _, ns = _parse(_run_line(override), runtime)
        assert ns.plugin_python == case["plugin_python"], side
        _, _, base_ns = _parse(_run_line(base), runtime)
        assert base_ns.plugin_python is None, side
        differing = [(a, b) for a, b in zip(_lines(override), _lines(base), strict=True) if a != b]
        assert len(differing) == 1, (side, differing)
        ((line, base_line),) = differing
        assert line == f"{base_line} --plugin-python {case['plugin_python']}", (side, line)


def test_both_jobs_pass_feature_capture_on_the_run_line_and_change_nothing_else(
    tmp_path: Path,
) -> None:
    """``capture_features``: each side's script differs from its ``no_raw_root`` script by
    the run line alone, which ends with ``--capture-features --capture-max-bytes <bytes>``
    on both sides (the field-by-field comparison above checks the two lines agree). The
    CLI's job brings the run folder home whole, so its features folders come with it."""
    case = _case("capture_features")
    plain = _case("no_raw_root")
    budget = case["capture_max_bytes"]
    expected = {
        **plain,
        "name": case["name"],
        "about": case["about"],
        "capture_features": True,
        "capture_max_bytes": budget,
    }
    assert case == expected
    assert "capture_features" not in [e["case"] for e in LEDGER["pending_app_cases"]]
    sides = {
        "cli": (_cli_script(case, tmp_path / "capture"), _cli_script(plain, tmp_path / "plain")),
        "app": (_app_script("capture_features"), _app_script("no_raw_root")),
    }
    for side, (captured, without) in sides.items():
        runtime = {"$STAGING": "0"} if side == "cli" else {}
        _, _, ns = _parse(_run_line(captured), runtime)
        assert ns.capture_features is True and ns.capture_max_bytes == budget, side
        _, _, plain_ns = _parse(_run_line(without), runtime)
        assert plain_ns.capture_features is False and plain_ns.capture_max_bytes is None, side
        pairs = zip(_lines(captured), _lines(without), strict=True)
        differing = [(a, b) for a, b in pairs if a != b]
        assert len(differing) == 1, (side, differing)
        ((line, plain_line),) = differing
        flags = f"--capture-features --capture-max-bytes {budget}"
        assert line == f"{plain_line} {flags}", (side, line)
    home = [line for line in sides["cli"][0].splitlines() if line.startswith("rsync -a ")]
    assert any(line.startswith('rsync -a "$SCRATCH/out/$RUN_ID/" ') for line in home), home


@pytest.mark.parametrize(
    ("name", "ends"),
    [
        ("own_code_recorded", ["--plugin-python", "/opt/envs/own/bin/python"]),
        ("own_code_no_record", ["--no-recorded-python"]),
        ("own_code_experiment", ["--no-recorded-python"]),
        ("own_code_overrides", ["--plugin-python", "/opt/envs/own/bin/python"]),
    ],
)
def test_both_sides_end_a_run_of_registered_code_as_its_record_says(
    name: str, ends: list[str], tmp_path: Path
) -> None:
    """The job of a run from a clone folder never reads the interpreter record: both run
    lines end with what the plan found there, and name ``code_build`` only when asked."""
    case = _case(name)
    for side, text in (("cli", _cli_script(case, tmp_path)), ("app", _app_script(name))):
        words = shlex.split(_run_line(text))
        assert words[-len(ends) :] == ends, (side, words)
        assert len([word for word in words if word.endswith("-python")]) == 1, (side, words)
        assert ("code_build=true" in words) == case["code"]["build"], (side, words)


@pytest.mark.parametrize(
    ("name", "end"),
    [
        ("own_code_recorded", ["--plugin-python", "/opt/envs/own/bin/python"]),
        ("own_code_no_record", ["--no-recorded-python"]),
    ],
)
def test_the_cli_writes_feature_capture_before_the_end_of_a_run_of_registered_code(
    name: str, end: list[str], tmp_path: Path
) -> None:
    """A run of registered code that also saves feature maps: the capture words come after the
    options and before what the plan says of the interpreter, and nothing else changes. The
    app's run line is held to the same order by its own tests (``run_plan.rs``)."""
    case = _case(name)
    captured = {**case, "capture_features": True, "capture_max_bytes": 1024}
    words = shlex.split(_run_line(_cli_script(captured, tmp_path / "capture")))
    plain = shlex.split(_run_line(_cli_script(case, tmp_path / "plain")))
    assert plain[-len(end) :] == end, plain
    flags = ["--capture-features", "--capture-max-bytes", "1024"]
    assert words == [*plain[: -len(end)], *flags, *end]


@pytest.mark.parametrize("state", ["missing", "not_executable"])
def test_neither_side_writes_a_job_for_a_recorded_interpreter_that_cannot_run(
    state: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The CLI refuses the plan with the sentence of the shared cases. The app's refusal is
    held to the same sentence by its own test of those cases (``model_code_plan.rs``)."""
    shared = json.loads((PARITY.parent / "model_code" / "vectors.json").read_text(encoding="utf-8"))
    (sentence,) = [
        record["refused"]
        for record in shared["records"]
        if record.get("interpreter") == state and "refused" in record
    ]
    case = {**_case("own_code_recorded"), "recorded_state": state}
    with pytest.raises(SystemExit) as caught:
        _cli_script(case, tmp_path)
    assert caught.value.code == 1
    said = _logical(capsys.readouterr().err, tmp_path)
    assert sentence.format(interpreter=case["recorded_python"]) in said
    assert not list(tmp_path.rglob("*.sbatch"))


def _experiment_cases() -> list[dict[str, Any]]:
    return [case for case in CASES["cases"] if "experiment" in case]


def test_the_experiment_cases_hold_coperceives_own_fault_text_and_preset_hashes() -> None:
    """The app takes a fault spec only as the text coperceive wrote for it, and checks a
    preset against the hashes the cluster lists: in the experiment cases that text is the
    CLI's own canonical text for the case's fault object, and the listed hashes are this
    coperceive's, so the app is held to real values and not to the fixture's own."""
    names = {case["name"] for case in _experiment_cases()}
    assert names == {
        "experiment_preset_own_request",
        "experiment_fault_v2",
        "experiment_config_overrides",
        "experiment_config_base_sha256",
        "experiment_fault_repair",
        "experiment_overrides_repair",
        "own_code_experiment",
        "own_code_overrides",
    }, names
    for case in _experiment_cases():
        fault = case["experiment"]["fault"]
        if fault is None:
            assert "perturbation" not in case, case["name"]
            continue
        assert PerturbationSpec.from_json(fault).canonical() == case["perturbation"]
        assert case["extra_agent"] in fault["agents"], case["name"]
    for listed in CASES["eval_presets"]:
        preset = get_preset(listed["id"])
        assert preset.sha256 == listed["sha256"], listed
        assert config_sha256(preset.config) == listed["config_sha256"], listed
    for case in _experiment_cases():
        evaluation = case["experiment"]["eval"]
        if evaluation["config_sha256"] is not None:
            assert evaluation["preset"] is not None, case["name"]
            (listed,) = [p for p in CASES["eval_presets"] if p["id"] == evaluation["preset"]["id"]]
            assert evaluation["config_sha256"] == listed["config_sha256"], case["name"]


def test_an_experiment_for_another_config_is_refused_with_both_hashes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``config_base_refusal`` of cases.json: the experiment of
    ``experiment_config_base_sha256`` with another ``config.base_sha256``. ``experiment
    plan`` refuses it before it writes a script; plan_parity.rs holds the app to the same
    words."""
    refusal = CASES["config_base_refusal"]
    case = json.loads(json.dumps(_case(refusal["case"])))
    fits = case["experiment"]["config"]["base_sha256"]
    case["experiment"]["config"]["base_sha256"] = refusal["base_sha256"]
    with pytest.raises(SystemExit) as stopped:
        _cli_script(case, tmp_path)
    assert stopped.value.code == 1
    error = capsys.readouterr().err
    assert f"config has sha256 {fits}, the experiment names" in error
    assert f"config.base_sha256 {refusal['base_sha256']}: {refusal['error']}" in error
    assert not list(tmp_path.rglob("*.sbatch"))


def test_an_experiments_config_overrides_reach_both_jobs_as_one_unchanged_word(
    tmp_path: Path,
) -> None:
    """``experiment_config_overrides``: the recorded text is coperceive's canonical text of
    the experiment's ``config.overrides`` (the app's builder writes it, held to the same
    bytes by ``tests/fixtures/config_overrides``), and both run lines carry it as the one
    word after the last ``--option``."""
    case = _case("experiment_config_overrides")
    rows = [
        Override(tuple(row["path"]), row["value"])
        for row in case["experiment"]["config"]["overrides"]
    ]
    assert rows and canonical(rows) == case["config_overrides"]
    sides = {"cli": _cli_script(case, tmp_path), "app": _app_script(case["name"])}
    for side, text in sides.items():
        words = shlex.split(_run_line(text))
        options = [words[at + 1] for at, word in enumerate(words) if word == "--option"]
        assert options[-1] == f"config_overrides={case['config_overrides']}", (side, options)
        assert [option.partition("=")[0] for option in options] == [
            "checkpoint",
            "trust_checkpoint_pickle",
            "config_overrides",
        ], side


def test_registered_code_and_overrides_together_keep_their_places_on_both_run_lines(
    tmp_path: Path,
) -> None:
    """``own_code_overrides``: an experiment that runs registered code and overrides values of
    the checkpoint's config. Both run lines have the options in the one order that ``coperceive
    experiment plan`` writes: the paths, the code's package and modules, the user's own, the
    overrides last. The CLI's check of the overrides gets the options and the interpreter of its
    own run line; ``src-tauri/tests/plan_parity.rs`` holds the app's check to the app's line."""
    case = _case("own_code_overrides")
    rows = case["experiment"]["config"]["overrides"]
    text = canonical([Override(tuple(row["path"]), row["value"]) for row in rows])
    assert rows and text == case["config_overrides"]
    asked: list[Any] = []
    cli = _cli_script(case, tmp_path, asked=asked)
    for side, script in (("cli", cli), ("app", _app_script(case["name"]))):
        words = shlex.split(_run_line(script))
        options = [words[at + 1] for at, word in enumerate(words) if word == "--option"]
        assert [option.partition("=")[0] for option in options] == [
            "checkpoint",
            "code_dir",
            "code_package",
            "code_build",
            "trust_checkpoint_pickle",
            "config_overrides",
        ], side
        assert options[-1] == f"config_overrides={text}", side
    ((_manifest, _spec, given, python),) = asked
    assert given["code_package"] == case["code"]["package"] and given["code_build"] is True
    assert given["config_overrides"] == text
    folder = f"/coperceive-models/github.com/example-lab/example-model/{case['code']['commit']}"
    assert str(given["code_dir"]).endswith(folder)
    assert python == _under(tmp_path, case["recorded_python"])


def test_an_experiment_fault_spec_reaches_both_jobs_as_one_unchanged_word(
    tmp_path: Path,
) -> None:
    """``experiment_fault_v2``: the agent id has single quotes, spaces, ``$``, a backtick
    and a leading ``-`` (no double quote or non-ASCII letter, which the canonical text
    escapes with a backslash that a job spec cannot hold). Both run lines carry the
    recorded text as the one word after ``--perturb``, select the two scenes, and nothing
    else of the job differs from the case without the fault but the scoring step's
    selection (the field comparison of the main test holds the rest)."""
    case = _case("experiment_fault_v2")
    sides = {"cli": _cli_script(case, tmp_path), "app": _app_script(case["name"])}
    for side, text in sides.items():
        words = shlex.split(_run_line(text))
        assert words[words.index("--perturb") + 1] == case["perturbation"], side
        assert words[words.index("--scene-ids") + 1] == "val00,val01", side
        assert "--protocol" not in words, side
        if shutil.which("bash") is not None:
            done = subprocess.run(["bash", "-n", "-c", text], capture_output=True, text=True)
            assert done.returncode == 0, (side, done.stderr)
    (score,) = [line for line in sides["app"].splitlines() if " eval run " in line]
    assert shlex.split(score)[-2:] == ["--scenes", "val00,val01"], score


def test_a_repair_reaches_both_jobs_word_for_word_and_changes_nothing_else(
    tmp_path: Path,
) -> None:
    """``experiment_fault_repair``: the ``experiment_fault_v2`` case with a repair whose
    option values hold a space, both quotes, ``$``, a backtick, a leading ``-`` and a
    non-ASCII letter. On each side the script is that case's with the repair words after the
    fault spec, at the end of the run line, and no other line differs. The two sides write
    those words with the same bytes, but for the one spelling in which their quoting helpers
    differ everywhere: a single quote inside a quoted word."""
    case, plain = _case("experiment_fault_repair"), _case("experiment_fault_v2")
    repair = case["repair"]
    values = "".join(option.partition("=")[2] for option in repair["options"])
    assert all(letter in values for letter in " '\"$`") and not values.isascii()
    assert any(option.partition("=")[2].startswith("-") for option in repair["options"])
    sides = {
        "cli": (_cli_script(case, tmp_path / "repair"), _cli_script(plain, tmp_path / "plain")),
        "app": (_app_script(case["name"]), _app_script(plain["name"])),
    }
    tails: dict[str, str] = {}
    for side, (with_repair, without) in sides.items():
        pairs = zip(with_repair.splitlines(), without.splitlines(), strict=True)
        ((line, plain_line),) = [(a, b) for a, b in pairs if a != b]
        assert line.startswith(f"{plain_line} "), (side, line)
        tails[side] = line.removeprefix(plain_line)
        assert shlex.split(tails[side]) == _repair_words(repair), side
        words = [word.replace("$STAGING", "0") for word in shlex.split(line)]
        selection = repair_selection(run_arguments(words[words.index("run") + 1 :]))
        assert selection is not None and selection.name == repair["name"], side
        assert ["=".join(option) for option in selection.options] == repair["options"], side
    assert tails["app"].replace("'\\''", "'\"'\"'") == tails["cli"]


def test_overrides_and_a_repair_together_keep_their_places_on_both_run_lines(
    tmp_path: Path,
) -> None:
    """``experiment_overrides_repair``: the ``experiment_fault_repair`` case with config
    overrides as well. On each side the script is that case's but for the run line, which has
    the recorded text as one more ``--option``, the last one, before the fault spec and the
    repair words: the order ``plan_sbatch`` writes. ``tests/test_repro_rerun_parity.py``
    holds that its job spec has both."""
    case, plain = _case("experiment_overrides_repair"), _case("experiment_fault_repair")
    text = case["config_overrides"]
    rows = case["experiment"]["config"]["overrides"]
    assert rows and canonical([Override(tuple(row["path"]), row["value"]) for row in rows]) == text
    without = json.loads(json.dumps({**case, "name": plain["name"], "about": plain["about"]}))
    del without["config_overrides"]
    without["experiment"]["config"]["overrides"] = []
    assert without == plain
    sides = {
        "cli": (_cli_script(case, tmp_path / "both"), _cli_script(plain, tmp_path / "repair")),
        "app": (_app_script(case["name"]), _app_script(plain["name"])),
    }
    for side, (both, repaired) in sides.items():
        pairs = zip(both.splitlines(), repaired.splitlines(), strict=True)
        ((line, repaired_line),) = [(a, b) for a, b in pairs if a != b]
        words = shlex.split(line)
        at = words.index(f"config_overrides={text}")
        assert words[at - 1] == "--option" and "--option" not in words[at:], (side, words)
        assert [*words[: at - 1], *words[at + 1 :]] == shlex.split(repaired_line), side
        fault = words.index("--perturb")
        assert at < fault, (side, words)
        assert words[fault + 1 :] == [case["perturbation"], *_repair_words(case["repair"])], side


@pytest.mark.parametrize(
    "rule", CASES["repair_rules"], ids=[rule["why"] for rule in CASES["repair_rules"]]
)
def test_the_cli_decides_each_repair_rule_as_the_app_or_where_the_app_cannot_know(
    rule: dict[str, Any],
) -> None:
    """The rows ``src-tauri/tests/plan_parity.rs`` holds the app to: ``refused`` and ``job``
    rows are refused by the CLI's own reading of the words (``activate``, when the job is
    planned and again when it starts), ``taken`` and ``app`` rows are not."""
    assert rule["decided"] in ("refused", "taken", "job", "app"), rule
    words = ["--scenes", "s", "--out", "o", "--run-id", "r", *_repair_words(rule["repair"])]
    refused = False
    with _fixture_repair_installed():
        try:
            selection = repair_selection(run_arguments(words))
            assert selection is not None
            activate(selection, perturbed=bool(rule["perturb"]), modalities=rule["modalities"])
        except CoperceiveError:
            refused = True
    assert refused == (rule["decided"] in ("refused", "job")), rule


def test_the_builtin_repair_the_app_offers_is_the_clis() -> None:
    """The name New experiment offers, and what the app knows that method reads."""
    listed = CASES["builtin_repair"]
    assert listed == {"name": BEV_GRID_SEARCH, "reads": "lidar"}
    assert BevGridSearch().modalities == (listed["reads"],)


def test_an_experiment_preset_and_named_protocol_reach_both_run_and_scoring_lines(
    tmp_path: Path,
) -> None:
    """``experiment_preset_own_request``: the experiment names the default protocol and an
    evaluation preset. Both run lines record ``--protocol default`` and select the two
    scenes; both scoring steps end with ``--protocol default --preset <id>``, and the app's
    names the two scenes before them. The path option comes before the other option on
    both run lines."""
    case = _case("experiment_preset_own_request")
    preset = case["experiment"]["eval"]["preset"]["id"]
    sides = {"cli": _cli_script(case, tmp_path), "app": _app_script(case["name"])}
    for side, text in sides.items():
        words = shlex.split(_run_line(text))
        assert words[words.index("--protocol") + 1] == "default", side
        assert words[words.index("--scene-ids") + 1] == "val03,val07", side
        options = [words[at + 1] for at, word in enumerate(words) if word == "--option"]
        assert [option.partition("=")[0] for option in options] == [
            "checkpoint",
            "trust_checkpoint_pickle",
        ], (side, options)
        (score,) = [line for line in text.splitlines() if " eval run " in line]
        assert shlex.split(score)[-4:] == ["--protocol", "default", "--preset", preset], side
    (score,) = [line for line in sides["app"].splitlines() if " eval run " in line]
    assert shlex.split(score)[-6:-4] == ["--scenes", "val03,val07"], score
