# SPDX-License-Identifier: Apache-2.0
"""A run's own Slurm GPU request and node features, and the job's ``module`` guard.

``coperceive model run --slurm`` takes ``--slurm-gres`` and ``--slurm-constraint`` (or the
two ``COPERCEIVE_SLURM_*`` variables). Both go into ``#SBATCH`` lines, which honour no
quoting, so a value outside the small grammar is refused and never quoted. The cases are
``tests/fixtures/slurm_resources/vectors.json``, which the desktop app's Rust tests read
too, so both sides refuse and accept the same values.

The module guard is tested by running the emitted script's first part, up to the module
lines, under a bash that has no ``module`` function. Nothing here calls a scheduler.
"""

from __future__ import annotations

import json
import shutil
import stat
import subprocess
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal, cast

import pytest
import yaml
from coperceive.cli import main
from coperceive.model import Scene
from coperceive.models.batch import RunOptions
from coperceive.models.slurm import (
    CONSTRAINT_ALLOWED,
    GRES_ALLOWED,
    MODULE_GUARD,
    MODULE_PURGE_IF_PRESENT,
    SlurmError,
    SlurmPlan,
    check_gres_type,
    plan_sbatch,
    validate_constraint,
    validate_gres,
)
from coperceive.models.spec import Manifest, load_manifest, parse_manifest, select_model
from coperceive.store import write_scene

from tests.cooperative import cooperative_scene
from tests.fake_model_plugin import MANIFEST as FAKE

REPO = Path(__file__).resolve().parents[1]
VECTORS: dict[str, Any] = json.loads(
    (REPO / "tests" / "fixtures" / "slurm_resources" / "vectors.json").read_text(encoding="utf-8")
)
GRES_VALID: list[str] = VECTORS["gres"]["valid"]
GRES_INVALID: list[str] = [case["value"] for case in VECTORS["gres"]["invalid"]]
CONSTRAINT_VALID: list[str] = VECTORS["constraint"]["valid"]
CONSTRAINT_INVALID: list[str] = [case["value"] for case in VECTORS["constraint"]["invalid"]]
PAIRS: list[dict[str, Any]] = VECTORS["pairs"]

Roots = tuple[Path, Path, Scene]


@pytest.fixture
def roots(tmp_path: Path) -> Roots:
    scene = replace(cooperative_scene(), scene_id="coop")
    scenes = tmp_path / "scenes"
    write_scene(scene, scenes / "coop")
    return scenes, tmp_path / "predictions", scene


def _manifest(
    *,
    gpu: bool = False,
    slurm_constraint: str | None = None,
    modules: tuple[str, ...] = (),
) -> Manifest:
    """The fake plugin's manifest with the resources and modules a case needs."""
    payload = cast(dict[str, Any], yaml.safe_load(FAKE.read_text(encoding="utf-8")))
    resources = payload["models"]["default"]["resources"]
    resources["gpu"] = gpu
    if slurm_constraint is not None:
        resources["slurm_constraint"] = slurm_constraint
    if modules:
        payload["environment"]["modules"] = list(modules)
    return parse_manifest(payload, source=FAKE)


def _plan(
    roots: Roots,
    manifest: Manifest,
    tmp_path: Path,
    *,
    gres: str | None = None,
    constraint: str | None = None,
    scratch_template: str = "/scratch/$USER/$SLURM_JOB_ID",
) -> SlurmPlan:
    scenes, out, scene = roots
    return plan_sbatch(
        manifest,
        select_model(manifest, "default"),
        scenes_root=scenes,
        scenes={"coop": scene},
        run_id="r1",
        out_root=out,
        options=RunOptions(),
        python=Path("/opt/venv/bin/python"),
        logs_dir=tmp_path / "logs",
        results_dir=tmp_path / "results",
        partition="test-partition",
        scratch_template=scratch_template,
        gres=gres,
        constraint=constraint,
    )


def _sbatch_lines(script: str) -> list[str]:
    return [line for line in script.splitlines() if line.startswith("#SBATCH ")]


def _cli(roots: Roots, tmp_path: Path, *extra: str) -> list[str]:
    scenes, out, _ = roots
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
        "/scratch/$USER/$SLURM_JOB_ID",
        *extra,
    ]


# -- the grammar, from the vectors both test suites read --------------------------------------


def test_the_allowed_texts_are_the_vector_files() -> None:
    """The Rust validators hold the same two sentences (src-tauri/src/hpc.rs tests)."""
    assert VECTORS["allowed"] == {"gres": GRES_ALLOWED, "constraint": CONSTRAINT_ALLOWED}


def test_the_vectors_cover_the_shell_matrix() -> None:
    """Spaces, both quote kinds, ``$``, backticks, a leading ``-``, newlines and non-ASCII
    are each among the refused values of both grammars."""
    for values in (GRES_INVALID, CONSTRAINT_INVALID):
        assert any(" " in value for value in values)
        assert any("'" in value for value in values)
        assert any('"' in value for value in values)
        assert any("$" in value for value in values)
        assert any("`" in value for value in values)
        assert any(value.startswith("-") for value in values)
        assert any("\n" in value for value in values)
        assert any(not value.isascii() for value in values)
        assert "" in values


@pytest.mark.parametrize("value", GRES_VALID)
def test_a_valid_gpu_request_is_taken_as_given(value: str) -> None:
    assert validate_gres(value) == value


@pytest.mark.parametrize("value", GRES_INVALID)
def test_an_invalid_gpu_request_is_refused_with_what_is_allowed(value: str) -> None:
    with pytest.raises(SlurmError) as caught:
        validate_gres(value, "--slurm-gres")
    message = str(caught.value)
    assert message.startswith("--slurm-gres: ") and GRES_ALLOWED in message, message


@pytest.mark.parametrize("value", CONSTRAINT_VALID)
def test_a_valid_constraint_is_taken_as_given(value: str) -> None:
    assert validate_constraint(value) == value


@pytest.mark.parametrize("value", CONSTRAINT_INVALID)
def test_an_invalid_constraint_is_refused_with_what_is_allowed(value: str) -> None:
    with pytest.raises(SlurmError) as caught:
        validate_constraint(value, "COPERCEIVE_SLURM_CONSTRAINT")
    message = str(caught.value)
    assert message.startswith("COPERCEIVE_SLURM_CONSTRAINT: "), message
    assert CONSTRAINT_ALLOWED in message, message


@pytest.mark.parametrize("pair", PAIRS, ids=[f"{p['gres']} {p['constraint']}" for p in PAIRS])
def test_a_typed_request_is_checked_against_the_manifests_constraint_only(
    pair: dict[str, Any], roots: Roots, tmp_path: Path
) -> None:
    """``pairs``: a typed GPU request beside the manifest's own constraint must be a type it
    names; a run that sets its own constraint is not checked."""
    gres, constraint = str(pair["gres"]), str(pair["constraint"])
    if pair["constraint_from"] == "manifest":
        manifest, own = _manifest(gpu=True, slurm_constraint=constraint), None
    else:
        # The manifest pins something else: the run's own pair replaces it unchecked.
        manifest, own = _manifest(gpu=True, slurm_constraint="typea"), constraint
    if pair["ok"]:
        header = _sbatch_lines(_plan(roots, manifest, tmp_path, gres=gres, constraint=own).script)
        assert f"#SBATCH --gres={gres}" in header
        assert f'#SBATCH --constraint="{constraint}"' in header
        return
    with pytest.raises(SlurmError, match="does not name it") as caught:
        _plan(roots, manifest, tmp_path, gres=gres, constraint=own)
    message = str(caught.value)
    assert gres in message and constraint in message and "--slurm-constraint" in message
    with pytest.raises(SlurmError, match="does not name it"):
        check_gres_type(gres, constraint)


# -- an invalid value never reaches a header ---------------------------------------------------


@pytest.mark.parametrize("value", GRES_INVALID)
def test_plan_sbatch_refuses_an_invalid_gpu_request(
    value: str, roots: Roots, tmp_path: Path
) -> None:
    with pytest.raises(SlurmError) as caught:
        _plan(roots, _manifest(gpu=True), tmp_path, gres=value)
    assert GRES_ALLOWED in str(caught.value)


@pytest.mark.parametrize("value", CONSTRAINT_INVALID)
def test_plan_sbatch_refuses_an_invalid_constraint(
    value: str, roots: Roots, tmp_path: Path
) -> None:
    with pytest.raises(SlurmError) as caught:
        _plan(roots, _manifest(gpu=True), tmp_path, constraint=value)
    assert CONSTRAINT_ALLOWED in str(caught.value)


def _is_refused(validate: Callable[[str], str], value: str) -> bool:
    try:
        validate(value)
    except SlurmError:
        return True
    return False


# The command line drops outer whitespace before it validates, as it does for the partition
# (and as the app's form does for its field). So a refused vector that is an accepted value
# with padding reaches the validator without it, and one that is only whitespace is "not
# given". Every other refused vector is refused on the command line too.
_CLI_VECTORS = [
    (flag, validate, value)
    for flag, validate, values in (
        ("--slurm-gres", validate_gres, GRES_INVALID),
        ("--slurm-constraint", validate_constraint, CONSTRAINT_INVALID),
    )
    for value in values
    if value
]
CLI_REFUSED = [
    (flag, value)
    for flag, validate, value in _CLI_VECTORS
    if value.strip() and _is_refused(validate, value.strip())
]
CLI_PADDED = [
    (flag, value)
    for flag, validate, value in _CLI_VECTORS
    if value.strip() and not _is_refused(validate, value.strip())
]
CLI_BLANK = [(flag, value) for flag, _, value in _CLI_VECTORS if not value.strip()]
_VARIABLES = {
    "--slurm-gres": "COPERCEIVE_SLURM_GRES",
    "--slurm-constraint": "COPERCEIVE_SLURM_CONSTRAINT",
}


def test_the_command_line_cases_are_all_the_refused_vectors() -> None:
    """Each non-empty refused vector is in exactly one of the three command-line groups, and
    only whitespace separates the padded and blank ones from an accepted value or none."""
    assert len(CLI_REFUSED) + len(CLI_PADDED) + len(CLI_BLANK) == len(_CLI_VECTORS)
    for flag in _VARIABLES:
        assert [value for found, value in CLI_BLANK if found == flag] == [" "]
        padded = [value for found, value in CLI_PADDED if found == flag]
        assert padded and all(value != value.strip() for value in padded), (flag, padded)
        # Spaces, quotes, `$`, backticks, a leading `-` and non-ASCII stay refused.
        refused = [value for found, value in CLI_REFUSED if found == flag]
        for needle in (" ", "'", '"', "$", "`", "\n"):
            assert any(needle in value for value in refused), (flag, needle)
        assert any(value.startswith("-") for value in refused), flag
        assert any(not value.isascii() for value in refused), flag


@pytest.mark.parametrize(("flag", "value"), CLI_REFUSED)
def test_the_cli_refuses_an_invalid_value_and_writes_no_script(
    flag: str,
    value: str,
    roots: Roots,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Every vector that is still refused once its outer whitespace is dropped, through the
    real command line (``--flag=value``, so a leading ``-`` reaches the validator): exit 1,
    the allowed forms on stderr, no sbatch written and no header printed."""
    _, out, _ = roots
    with pytest.raises(SystemExit) as caught:
        main(_cli(roots, tmp_path, f"{flag}={value}"))
    assert caught.value.code == 1
    printed = capsys.readouterr()
    allowed = GRES_ALLOWED if flag == "--slurm-gres" else CONSTRAINT_ALLOWED
    assert f"{flag}: " in printed.err and allowed in printed.err, printed.err
    assert "#SBATCH" not in printed.out
    assert not (out / ".slurm" / "r1.sbatch").exists()


@pytest.mark.parametrize(("flag", "value"), CLI_PADDED)
@pytest.mark.parametrize("through", ["flag", "variable"])
def test_the_cli_drops_outer_whitespace_and_writes_the_value_that_remains(
    through: str,
    flag: str,
    value: str,
    roots: Roots,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A padded value (a trailing newline from a file, a space from a copy) is the value
    without its padding, from the flag and from the variable alike: the header line holds
    exactly that value, and no padding character reaches the script."""
    _, out, _ = roots
    variable = _VARIABLES[flag]
    if through == "flag":
        main(_cli(roots, tmp_path, f"{flag}={value}"))
    else:
        monkeypatch.setenv(variable, value)
        main(_cli(roots, tmp_path))
    name = flag.removeprefix("--slurm-")
    line = f"--{name}={value.strip()}" if name == "gres" else f'--{name}="{value.strip()}"'
    source = flag if through == "flag" else variable
    assert f"--{name} from {source}\n" in capsys.readouterr().out
    # Read without newline translation: the header line ends right after the value.
    written = (out / ".slurm" / "r1.sbatch").read_bytes().decode("utf-8")
    assert f"#SBATCH {line}\n" in written
    assert written.count(f"#SBATCH --{name}") == 1 and "\r" not in written


@pytest.mark.parametrize(("flag", "value"), CLI_BLANK)
def test_a_blank_flag_or_variable_is_not_given(
    flag: str,
    value: str,
    roots: Roots,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Whitespace alone is no value, as a blank Node features field in the app is none: the
    fake model (a CPU model without a constraint) keeps its header."""
    monkeypatch.setenv(_VARIABLES[flag], value)
    main(_cli(roots, tmp_path, f"{flag}={value}"))
    text = capsys.readouterr().out
    assert "--gres" not in text and "--constraint" not in text
    # A blank flag does not hide a variable that holds a value.
    monkeypatch.setenv("COPERCEIVE_SLURM_GRES", "gpu:typeb:2")
    monkeypatch.setenv("COPERCEIVE_SLURM_CONSTRAINT", "featc")
    main(_cli(roots, tmp_path, f"{flag}={value}"))
    text = capsys.readouterr().out
    assert "#SBATCH --gres=gpu:typeb:2\n" in text and '#SBATCH --constraint="featc"\n' in text


# -- precedence: the run's own value, then the manifest, then the default ----------------------


def test_the_runs_own_values_win_over_the_manifest_and_the_default(
    roots: Roots, tmp_path: Path
) -> None:
    logs = (tmp_path / "logs").resolve()
    tail = [
        f"#SBATCH --output={logs}/%x-%j.out",
        f"#SBATCH --error={logs}/%x-%j.err",
        "#SBATCH --mail-type=END,FAIL",
    ]
    head = ["#SBATCH --job-name=model-fake-r1", "#SBATCH --partition=test-partition"]
    middle = ["#SBATCH --cpus-per-task=1", "#SBATCH --mem=2G", "#SBATCH --time=00:20:00"]
    middle.append("#SBATCH --signal=B:TERM@120")

    # The default: a GPU model asks for gpu:1, a CPU model for nothing; no constraint.
    plan = _plan(roots, _manifest(gpu=True), tmp_path)
    assert _sbatch_lines(plan.script) == [*head, "#SBATCH --gres=gpu:1", *middle, *tail]
    assert (plan.gres, plan.constraint) == ("gpu:1", None)
    plan = _plan(roots, _manifest(), tmp_path)
    assert _sbatch_lines(plan.script) == [*head, *middle, *tail]
    assert (plan.gres, plan.constraint) == (None, None)

    # The manifest's constraint, when the run sets none.
    pinned = _manifest(gpu=True, slurm_constraint="feata")
    plan = _plan(roots, pinned, tmp_path)
    assert _sbatch_lines(plan.script) == [
        *head,
        "#SBATCH --gres=gpu:1",
        *middle,
        '#SBATCH --constraint="feata"',
        *tail,
    ]
    assert (plan.gres, plan.constraint) == ("gpu:1", "feata")

    # The run's own request replaces both, in the same header places.
    plan = _plan(roots, pinned, tmp_path, gres="gpu:typea:2", constraint="featb|featc")
    assert _sbatch_lines(plan.script) == [
        *head,
        "#SBATCH --gres=gpu:typea:2",
        *middle,
        '#SBATCH --constraint="featb|featc"',
        *tail,
    ]
    assert (plan.gres, plan.constraint) == ("gpu:typea:2", "featb|featc")

    # One value alone: the other keeps its manifest or default value.
    plan = _plan(roots, pinned, tmp_path, constraint="featb&featc")
    assert "#SBATCH --gres=gpu:1" in _sbatch_lines(plan.script)
    assert '#SBATCH --constraint="featb&featc"' in _sbatch_lines(plan.script)
    plan = _plan(roots, _manifest(gpu=True), tmp_path, gres="gpu:2")
    assert "#SBATCH --gres=gpu:2" in _sbatch_lines(plan.script)
    assert not any("--constraint" in line for line in _sbatch_lines(plan.script))

    # A CPU model takes a GPU request the run makes itself.
    plan = _plan(roots, _manifest(), tmp_path, gres="gpu:1")
    assert _sbatch_lines(plan.script) == [*head, "#SBATCH --gres=gpu:1", *middle, *tail]


def test_the_runs_own_values_change_only_the_header(roots: Roots, tmp_path: Path) -> None:
    """With both values set, the script differs from the one without them only by the two
    header lines and the two comments that say whose request they are."""
    manifest = _manifest(gpu=True, slurm_constraint="feata", modules=("tool/1.0",))
    plain = _plan(roots, manifest, tmp_path).script.splitlines()
    own = _plan(
        roots, manifest, tmp_path, gres="gpu:typea:1", constraint="feata|featb"
    ).script.splitlines()
    comments = [
        "# --gres is this run's own request, not the manifest's default.",
        "# --constraint is this run's own request, not the manifest's slurm_constraint.",
    ]
    assert [line for line in own if line not in plain] == [
        *comments,
        "#SBATCH --gres=gpu:typea:1",
        '#SBATCH --constraint="feata|featb"',
    ]
    assert [line for line in plain if line not in own] == [
        "#SBATCH --gres=gpu:1",
        '#SBATCH --constraint="feata"',
    ]
    assert len(own) == len(plain) + len(comments)
    assert not any(line in plain for line in comments)
    # The inner command never gets a Slurm flag, and no line names one.
    assert "--slurm" not in "\n".join(own)


@pytest.mark.parametrize(
    ("golden", "manifest", "model"),
    [
        (
            "tests/fixtures/eval_pipeline/griffin-vehicle.sbatch",
            "plugins/griffin/coperceive_griffin_model/model.yaml",
            "vehicle-side",
        ),
        (
            "tests/fixtures/opencood/cobevt-lidar-v2xset-r1.sbatch",
            "plugins/opencood/coperceive_opencood_model/model.yaml",
            "cobevt-lidar-v2xset",
        ),
    ],
    ids=["griffin", "opencood"],
)
def test_without_the_options_a_shipped_models_header_is_its_manifests(
    golden: str, manifest: str, model: str
) -> None:
    """The two whole-script goldens are jobs made without the two options
    (test_eval_pipeline_dry_run.py and test_opencood_plugin.py compare them byte for byte
    with what ``model run --slurm`` prints). Their resource lines are what the manifest alone
    gives, in the order the header always had: ``gpu:1`` for ``gpu: true``, the manifest's
    ``slurm_constraint`` or no such line, and no note about a run's own request. One model
    pins a GPU class and one does not, so both branches are held."""
    text = (REPO / golden).read_text(encoding="utf-8")
    resources = select_model(load_manifest(REPO / manifest), model).resources
    assert resources.gpu
    pinned = resources.slurm_constraint or None
    header = _sbatch_lines(text)
    expected = ["job-name", "partition", "gres", "cpus-per-task", "mem", "time", "signal"]
    expected += ["constraint"] if pinned else []
    expected += ["output", "error", "mail-type"]
    assert [line.split("=", 1)[0] for line in header] == [f"#SBATCH --{name}" for name in expected]
    assert "#SBATCH --gres=gpu:1" in header
    assert f"#SBATCH --cpus-per-task={resources.cpus}" in header
    assert f"#SBATCH --mem={resources.memory_gb}G" in header
    if pinned:
        assert f'#SBATCH --constraint="{pinned}"' in header
    assert "this run's own request" not in text


# -- the command line --------------------------------------------------------------------------


def test_the_flags_reach_the_header_and_the_cli_says_where_each_came_from(
    roots: Roots, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _, out, _ = roots
    main(
        _cli(
            roots,
            tmp_path,
            "--slurm-gres",
            "gpu:typea:1",
            "--slurm-constraint",
            "feata|featb",
        )
    )
    text = capsys.readouterr().out
    assert "#SBATCH --gres=gpu:typea:1\n" in text
    assert '#SBATCH --constraint="feata|featb"\n' in text
    assert "--gres from --slurm-gres\n" in text
    assert "--constraint from --slurm-constraint\n" in text
    written = (out / ".slurm" / "r1.sbatch").read_text(encoding="utf-8")
    assert "#SBATCH --gres=gpu:typea:1\n" in written
    assert '#SBATCH --constraint="feata|featb"\n' in written
    if shutil.which("bash") is not None:
        done = subprocess.run(["bash", "-n", "-c", written], capture_output=True, text=True)
        assert done.returncode == 0, done.stderr


def test_the_flag_wins_over_the_variable_and_empty_values_are_not_given(
    roots: Roots,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """As ``--slurm-partition`` and ``COPERCEIVE_SLURM_PARTITION``: the flag first, then the
    variable; an empty flag or variable is not a value (padded and blank ones: the two
    tests above)."""
    monkeypatch.setenv("COPERCEIVE_SLURM_GRES", "gpu:typeb:2")
    monkeypatch.setenv("COPERCEIVE_SLURM_CONSTRAINT", "featc")
    main(_cli(roots, tmp_path))
    text = capsys.readouterr().out
    assert "#SBATCH --gres=gpu:typeb:2\n" in text and '#SBATCH --constraint="featc"\n' in text
    assert "--gres from COPERCEIVE_SLURM_GRES\n" in text
    assert "--constraint from COPERCEIVE_SLURM_CONSTRAINT\n" in text

    # The flag wins over the variable, one value at a time.
    main(_cli(roots, tmp_path, "--slurm-gres", "gpu:typea:1"))
    text = capsys.readouterr().out
    assert "#SBATCH --gres=gpu:typea:1\n" in text and '#SBATCH --constraint="featc"\n' in text
    assert "--gres from --slurm-gres\n" in text
    assert "--constraint from COPERCEIVE_SLURM_CONSTRAINT\n" in text

    # Empty values are not values: the fake model is a CPU model with no constraint.
    monkeypatch.setenv("COPERCEIVE_SLURM_GRES", "")
    monkeypatch.setenv("COPERCEIVE_SLURM_CONSTRAINT", "")
    main(_cli(roots, tmp_path, "--slurm-gres", "", "--slurm-constraint", ""))
    text = capsys.readouterr().out
    assert "--gres" not in text and "--constraint" not in text

    # A bad variable is refused by name, as a bad flag is.
    monkeypatch.setenv("COPERCEIVE_SLURM_GRES", "gpu:$(id):1")
    with pytest.raises(SystemExit) as caught:
        main(_cli(roots, tmp_path))
    assert caught.value.code == 1
    err = capsys.readouterr().err
    assert "COPERCEIVE_SLURM_GRES: " in err and GRES_ALLOWED in err


def test_without_the_new_flags_the_cli_prints_what_it_printed_before(
    roots: Roots, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """No flag and no variable: no source line, no comment, and the header of a CPU model
    without a constraint."""
    main(_cli(roots, tmp_path))
    text = capsys.readouterr().out
    logs = (tmp_path / "logs").resolve()
    assert _sbatch_lines(text) == [
        "#SBATCH --job-name=model-fake-r1",
        "#SBATCH --partition=test-partition",
        "#SBATCH --cpus-per-task=1",
        "#SBATCH --mem=2G",
        "#SBATCH --time=00:20:00",
        "#SBATCH --signal=B:TERM@120",
        f"#SBATCH --output={logs}/%x-%j.out",
        f"#SBATCH --error={logs}/%x-%j.err",
        "#SBATCH --mail-type=END,FAIL",
    ]
    before_script = text[: text.index("#!/bin/bash")].splitlines()
    # Two files are written before the script is printed: the script and its job spec.
    assert [line.split(" ", 1)[0] for line in before_script] == ["wrote", "wrote", "--time"]
    assert "this run's own request" not in text


# -- the module guard: the script's first part under a bash without `module` -------------------


def _prologue(script: str) -> str:
    """The script up to and including its module lines (everything before PYTHONPATH)."""
    head, found, _ = script.partition("\nexport PYTHONPATH=")
    assert found, "the script has no PYTHONPATH line"
    return head + "\necho PROLOGUE_DONE\n"


ModuleKind = Literal["absent", "program", "function", "alias"]
# A shell that defines `module` as a function and exports it, then starts the batch shell
# (`$0` is bash, `$1` the script): how the function reaches a job from the shell that
# submitted it, and the form `module` has on a real cluster.
_EXPORTING_SHELL = (
    'module() { echo "$*" >> "$MODULE_LOG"; }\n'
    "export -f module\n"
    'exec "$0" --noprofile --norc -c "$1"\n'
)


def _run_prologue(
    script: str, tmp_path: Path, *, module: ModuleKind
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """Run the prologue under a bash started with an environment of its own: no exported
    ``module`` function of the machine the test runs on can leak in. ``module`` says what
    the batch shell has under that name: nothing, a stand-in program on PATH, a function the
    submitting shell exported, or an alias (which a non-interactive bash does not expand).
    The stand-ins record their arguments."""
    bash = shutil.which("bash")
    assert bash is not None
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir(exist_ok=True)
    log = tmp_path / "module.log"
    log.unlink(missing_ok=True)
    program = fake_bin / "module"
    program.unlink(missing_ok=True)
    if module == "program":
        program.write_text('#!/bin/sh\necho "$*" >> "$MODULE_LOG"\n', encoding="utf-8")
        program.chmod(program.stat().st_mode | stat.S_IEXEC)
    # Only the two programs the prologue runs are on PATH, so a `module` program of the
    # machine the test runs on cannot be found either.
    for tool in ("mkdir", "rm"):
        found = shutil.which(tool)
        assert found is not None, tool
        if not (fake_bin / tool).exists():
            (fake_bin / tool).symlink_to(found)
    environment = {
        "PATH": str(fake_bin),
        "USER": "tester",
        "SLURM_JOB_ID": "1",
        "HOME": str(tmp_path),
        "MODULE_LOG": str(log),
    }
    prologue = _prologue(script)
    command = [bash, "--noprofile", "--norc", "-c", prologue]
    if module == "function":
        command = [bash, "--noprofile", "--norc", "-c", _EXPORTING_SHELL, bash, prologue]
    elif module == "alias":
        command[-1] = "alias module=true\n" + prologue
    done = subprocess.run(
        command,
        env=environment,
        capture_output=True,
        text=True,
    )
    calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return done, calls


def _job_scratch(tmp_path: Path) -> str:
    return f"{tmp_path}/scratch/$SLURM_JOB_ID"


def test_a_job_that_loads_modules_stops_with_a_message_when_module_is_missing(
    roots: Roots, tmp_path: Path
) -> None:
    """Before the guard this part of the script died with ``module: command not found`` and
    exit 127. Now it stops with exit 1 and says what happened and what to do."""
    if shutil.which("bash") is None:
        pytest.skip("no bash")
    manifest = _manifest(gpu=True, modules=("tool/1.0",))
    script = _plan(roots, manifest, tmp_path, scratch_template=_job_scratch(tmp_path)).script
    lines = script.splitlines()
    purge = lines.index("module purge")
    assert tuple(lines[purge - len(MODULE_GUARD) : purge]) == MODULE_GUARD
    assert lines[purge + 1] == "module load tool/1.0"

    # An alias named `module` is no `module` for a batch shell either: a non-interactive
    # bash does not expand it, so the loads could not run.
    for kind in ("absent", "alias"):
        done, calls = _run_prologue(script, tmp_path, module=cast(ModuleKind, kind))
        assert done.returncode == 1, (kind, done.returncode, done.stderr)
        assert "command not found" not in done.stderr, (kind, done.stderr)
        assert "has no 'module' command" in done.stderr and "login shell" in done.stderr, kind
        # What to do, for a script submitted by hand, by the CLI or by the app.
        assert "Nothing was run." in done.stderr and "administrators" in done.stderr, kind
        assert "PROLOGUE_DONE" not in done.stdout and calls == [], kind
        # The EXIT trap still removed the job's scratch.
        assert not (tmp_path / "scratch" / "1").exists(), kind


@pytest.mark.parametrize("kind", ["function", "program"])
def test_a_job_that_loads_modules_purges_and_loads_them_when_module_exists(
    kind: ModuleKind, roots: Roots, tmp_path: Path
) -> None:
    """``module`` as the function the submitting shell exported (its real form), and as a
    program on PATH: the guard passes, then the purge and the loads run in order."""
    if shutil.which("bash") is None:
        pytest.skip("no bash")
    manifest = _manifest(gpu=True, modules=("tool/1.0", "other/2"))
    script = _plan(roots, manifest, tmp_path, scratch_template=_job_scratch(tmp_path)).script
    done, calls = _run_prologue(script, tmp_path, module=kind)
    assert done.returncode == 0, done.stderr
    assert "PROLOGUE_DONE" in done.stdout
    assert calls == ["purge", "load tool/1.0", "load other/2"]


def test_a_job_that_loads_no_modules_runs_on_without_module(roots: Roots, tmp_path: Path) -> None:
    """No interpreter module and no manifest modules: nothing needs ``module``, so a shell
    without it skips the purge and the job goes on; a shell with it still purges."""
    if shutil.which("bash") is None:
        pytest.skip("no bash")
    script = _plan(roots, _manifest(), tmp_path, scratch_template=_job_scratch(tmp_path)).script
    lines = script.splitlines()
    # All of the guard but its last line, a plain `fi`.
    assert "module purge" not in lines and not any(line in lines for line in MODULE_GUARD[:-1])
    guarded = lines.index(MODULE_PURGE_IF_PRESENT[-1])
    assert tuple(lines[guarded - 2 : guarded + 1]) == MODULE_PURGE_IF_PRESENT

    for kind in ("absent", "alias"):
        done, calls = _run_prologue(script, tmp_path, module=cast(ModuleKind, kind))
        assert done.returncode == 0, (kind, done.stderr)
        assert "PROLOGUE_DONE" in done.stdout and calls == [], kind
        assert "command not found" not in done.stderr, kind

    for kind in ("function", "program"):
        done, calls = _run_prologue(script, tmp_path, module=cast(ModuleKind, kind))
        assert done.returncode == 0, (kind, done.stderr)
        assert "PROLOGUE_DONE" in done.stdout and calls == ["purge"], kind


def test_the_apps_job_writes_the_same_guard() -> None:
    """Each committed app render (held byte for byte to the app's renderer by
    ``src-tauri/tests/plan_parity.rs``) that loads modules has the CLI's guard lines right
    before ``module purge``, so the two sides cannot drift apart unnoticed. A render that
    loads none has no module line and no guard at all: there the CLI writes its purge behind
    a test for ``module``, the one listed difference (tests/test_plan_parity.py)."""
    renders = sorted((REPO / "tests" / "fixtures" / "plan_parity" / "app").glob("*.sbatch"))
    guarded: list[str] = []
    without: list[str] = []
    for render in renders:
        lines = render.read_text(encoding="utf-8").splitlines()
        if "module purge" in lines:
            purge = lines.index("module purge")
            assert tuple(lines[purge - len(MODULE_GUARD) : purge]) == MODULE_GUARD, render.name
            guarded.append(render.name)
            continue
        # The lines before the first here-document are the job's own shell lines.
        own = lines[: next(i for i, line in enumerate(lines) if line.endswith("<<'PY' || true"))]
        assert not any(line.startswith("module ") for line in own), render.name
        assert not any(line in own for line in (*MODULE_GUARD, *MODULE_PURGE_IF_PRESENT)), (
            render.name
        )
        without.append(render.name)
    assert guarded and without == ["no_modules.sbatch"], (guarded, without)
