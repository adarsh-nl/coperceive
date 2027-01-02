# SPDX-License-Identifier: Apache-2.0
"""The login-node commands the desktop app runs over SSH stay free of heavy imports.

On a busy login node with the environment on a network file system, importing pyarrow,
numpy and the CLI's other command modules took most of a 45-55 s ``dataset index``
(2026-12-04, v0.1.2; the index itself took about 4 s). These tests keep ``remote scan``,
``dataset index``, ``capabilities`` and ``--version`` from importing them again, and keep
the lazy command table in ``coperceive/cli.py`` in step with the parsers.

Without those packages ``--version`` still took 20 to 50 s there (2027-01-01): each module of
the standard library is a file to open as well, and every open waited 0.1 to 0.2 s. So these
commands may not load the standard library's large families of modules either.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
from coperceive import cli


def _loaded_after(code: str) -> set[str]:
    """Top-level module names loaded after running ``code`` in a fresh interpreter."""
    probe = (
        "import sys\n"
        f"{code}\n"
        "import json\n"
        "print(json.dumps(sorted({name.split('.')[0] for name in sys.modules})))\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", probe], check=True, capture_output=True, text=True, timeout=120
    ).stdout
    return set(json.loads(out.strip().splitlines()[-1]))


def test_remote_scan_loads_no_numpy_pyarrow_pil_or_yaml() -> None:
    loaded = _loaded_after(
        "from coperceive.cli import build_parser\n"
        "import coperceive.remote.scan\n"
        "build_parser('remote').parse_args(['remote', 'scan', '--root', '/r', '--path', '.'])"
    )
    assert not loaded & {"numpy", "pyarrow", "PIL", "yaml"}


def test_dataset_index_loads_no_pyarrow_or_pil() -> None:
    loaded = _loaded_after(
        "from coperceive.cli import build_parser\n"
        "import coperceive.cluster_datasets\n"
        "build_parser('dataset').parse_args(\n"
        "    ['dataset', 'index', '--adapter', 'v2v4real', '--raw-root', '/r', '--split', 'test']\n"
        ")"
    )
    assert not loaded & {"pyarrow", "PIL"}


@pytest.mark.parametrize("argv", [["capabilities"], ["--version"]])
def test_probe_commands_load_no_numpy_or_pyarrow(argv: list[str]) -> None:
    loaded = _loaded_after(
        f"from coperceive.cli import main\ntry:\n    main({argv!r})\nexcept SystemExit:\n    pass"
    )
    assert not loaded & {"numpy", "pyarrow", "PIL", "yaml"}


def _module_names_after(code: str) -> set[str]:
    """Full module names loaded after running ``code`` in a fresh interpreter."""
    probe = f"import sys\n{code}\nimport json\nprint(json.dumps(sorted(sys.modules)))\n"
    out = subprocess.run(
        [sys.executable, "-c", probe], check=True, capture_output=True, text=True, timeout=120
    ).stdout
    return set(json.loads(out.strip().splitlines()[-1]))


def _added_by_command(argv: list[str]) -> set[str]:
    """What ``python -m coperceive ARGV`` loads beyond a bare interpreter that runs a module."""
    probe = (
        "import runpy, sys\n"
        "before = set(sys.modules)\n"
        f"sys.argv = ['coperceive', *{argv!r}]\n"
        "from coperceive.__main__ import main\n"
        "main()\n"
        "added = sorted(set(sys.modules) - before)\n"
        "import json\n"
        "print(json.dumps(added))\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", probe], check=True, capture_output=True, text=True, timeout=120
    ).stdout
    return set(json.loads(out.strip().splitlines()[-1]))


def test_the_version_loads_nothing_but_the_file_that_knows_it() -> None:
    assert _added_by_command(["--version"]) == {
        "coperceive",
        "coperceive.__main__",
        "coperceive._version",
    }


_SLOW_TO_LOAD = {
    *("email", "http.client", "urllib.request", "socket", "ssl", "subprocess", "zipfile"),
    *("importlib.metadata", "dataclasses", "inspect", "ast", "csv", "tempfile"),
    *("numpy", "pyarrow", "PIL", "yaml", "coperceive.model", "coperceive.remote.manager"),
}


@pytest.mark.parametrize("command", ["scan", "scan --shallow --progress-json", "capabilities"])
def test_the_probes_over_ssh_load_no_large_family_of_modules(command: str, tmp_path: Path) -> None:
    name, *flags = command.split()
    argv = [name] if name != "scan" else ["remote", name, "--root", str(tmp_path), "--path", "."]
    loaded = _added_by_command([*argv, *flags])
    assert not loaded & _SLOW_TO_LOAD
    ours = {module for module in loaded if module.startswith("coperceive.")}
    assert len(ours) <= 7, sorted(ours)


@pytest.mark.parametrize(
    "first",
    [
        "from coperceive import transform",
        "import coperceive; transform = coperceive.transform",
        "from coperceive import SE3, transform",
        "import coperceive.transform; from coperceive import transform",
        "from coperceive.transform import Frame; from coperceive import transform",
        "scope = {}; exec('from coperceive import *', scope); transform = scope['transform']",
    ],
)
def test_the_package_gives_the_function_transform_in_every_order(first: str) -> None:
    """``coperceive.transform`` is a function and a module. Whatever a fresh interpreter imports
    first, the package gives the function."""
    code = (
        f"{first}\n"
        "import coperceive, types\n"
        "assert type(transform) is types.FunctionType, transform\n"
        "assert coperceive.transform is transform\n"
        "import coperceive.transform\n"
        "assert coperceive.transform is transform"
    )
    assert "coperceive" in _loaded_after(code)


def test_importing_the_package_still_reaches_its_modules_and_names() -> None:
    modules = ("assoc", "diagnostics", "errors", "model", "project", "query", "sample", "se3")
    code = (
        "import coperceive\n"
        f"for name in {modules!r}:\n"
        "    assert getattr(coperceive, name).__name__ == f'coperceive.{name}'\n"
        "assert set(coperceive.__all__) <= set(dir(coperceive))\n"
        "scope = {}\n"
        "exec('from coperceive import *', scope)\n"
        "assert set(coperceive.__all__) <= set(scope)"
    )
    assert "coperceive" in _loaded_after(code)


def test_the_ros2_converter_is_imported_only_when_its_command_runs() -> None:
    """Other commands never load it; its parser loads argparse code only, no reader."""
    other = _module_names_after(
        "from coperceive.cli import main\ntry:\n    main(['capabilities'])\n"
        "except SystemExit:\n    pass"
    )
    assert not {name for name in other if name.startswith("coperceive.ros2")}
    parsed = _module_names_after(
        "from coperceive.cli import build_parser\n"
        "build_parser('ros2').parse_args(\n"
        "    ['ros2', 'convert', 'recording', '--config', 'topics.yaml', '--out', 'scene']\n"
        ")"
    )
    assert "coperceive.ros2.commands" in parsed
    heavy = {"coperceive.ros2.convert", "coperceive.ros2.bag", "coperceive.ros2.cdr"}
    assert not parsed & (heavy | {"coperceive.ros2.config", "numpy", "pyarrow", "PIL", "yaml"})


def test_the_package_still_exports_its_lazy_names() -> None:
    import coperceive
    from coperceive import read_scene, write_scene
    from coperceive.store import read_scene as store_read_scene

    assert read_scene is store_read_scene
    assert callable(write_scene)
    assert isinstance(coperceive.__version__, str) and coperceive.__version__
    for name in coperceive.__all__:
        assert getattr(coperceive, name) is not None
    with pytest.raises(AttributeError):
        _ = coperceive.no_such_name  # pyright: ignore[reportAttributeAccessIssue]


def test_the_lazy_command_table_matches_the_parsers_each_module_adds() -> None:
    internal = cli._top_level_commands(cli._build_parser(()))  # pyright: ignore[reportPrivateUsage]
    listed: set[str] = set()
    for module, names in cli._COMMAND_MODULES:  # pyright: ignore[reportPrivateUsage]
        added = cli._top_level_commands(cli._build_parser((module,))) - internal  # pyright: ignore[reportPrivateUsage]
        assert added == set(names), module
        listed |= added
    everything = cli._top_level_commands(cli.build_parser())  # pyright: ignore[reportPrivateUsage]
    assert everything == internal | listed
    assert not internal & listed


def test_each_command_builds_only_its_own_module() -> None:
    assert cli._modules_for("remote") == ("coperceive.remote.commands",)  # pyright: ignore[reportPrivateUsage]
    assert cli._modules_for("eval") == ("coperceive.evaluation.commands",)  # pyright: ignore[reportPrivateUsage]
    assert cli._modules_for("dataset") == ()  # pyright: ignore[reportPrivateUsage]
    assert cli._modules_for(None) == cli._ALL_MODULES  # pyright: ignore[reportPrivateUsage]
    assert cli._modules_for("no-such-command") == cli._ALL_MODULES  # pyright: ignore[reportPrivateUsage]


def test_an_unknown_command_still_lists_every_choice(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["no-such-command"])
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "invalid choice" in err
    # Python 3.12 quotes each choice and 3.13 does not: match the bare word.
    listed = set(re.findall(r"[a-z][a-z-]*", err.split("choose from", 1)[1]))
    for name in ("dataset", "remote", "eval", "model", "maps"):
        assert name in listed


def test_version_prints_the_package_version(capsys: pytest.CaptureFixture[str]) -> None:
    from coperceive._version import version

    with pytest.raises(SystemExit) as exc:
        cli.main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out == f"coperceive {version()}\n"


def test_command_of_takes_the_first_non_option() -> None:
    assert cli._command_of(["remote", "scan", "--root", "/r"]) == "remote"  # pyright: ignore[reportPrivateUsage]
    assert cli._command_of(["-h"]) is None  # pyright: ignore[reportPrivateUsage]
    assert cli._command_of([]) is None  # pyright: ignore[reportPrivateUsage]


def test_help_without_a_command_lists_every_command() -> None:
    parser = cli.build_parser()
    assert isinstance(parser, argparse.ArgumentParser)
    text = parser.format_help()
    for name in ("dataset", "remote", "eval", "predictions", "model", "maps", "repro"):
        assert name in text


def test_the_progress_module_loads_no_numpy_pyarrow_pil_or_yaml() -> None:
    loaded = _loaded_after("import coperceive.progress_json")
    assert not loaded & {"numpy", "pyarrow", "PIL", "yaml"}


def test_dataset_index_says_started_before_its_heavy_imports(tmp_path: Path) -> None:
    """With --progress-json the app hears from the cluster before the imports' wait."""
    missing = str(tmp_path / "missing")
    argv = ["dataset", "index", "--adapter", "opv2v", "--raw-root", missing, "--progress-json"]
    probe = (
        "import io, json, sys\n"
        "from coperceive.cli import main\n"
        "seen = []\n"
        "class Recorder(io.StringIO):\n"
        "    def write(self, text):\n"
        "        if text.strip():\n"
        "            heavy = 'coperceive.cluster_datasets' in sys.modules\n"
        "            seen.append([text, heavy, 'numpy' in sys.modules])\n"
        "        return super().write(text)\n"
        "real, sys.stdout = sys.stdout, Recorder()\n"
        f"try:\n    main({argv!r})\nexcept SystemExit:\n    pass\n"
        "sys.stdout = real\n"
        "print(json.dumps(seen))\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", probe], check=True, capture_output=True, text=True, timeout=120
    ).stdout
    seen = json.loads(out.strip().splitlines()[-1])
    first_text, cluster_datasets_loaded, numpy_loaded = seen[0]
    assert json.loads(first_text) == {"schema": "coperceive-progress-1", "event": "started"}
    assert (cluster_datasets_loaded, numpy_loaded) == (False, False)
    last = json.loads(seen[-1][0])
    assert last["event"] == "result" and last["document"]["status"] == "error"
