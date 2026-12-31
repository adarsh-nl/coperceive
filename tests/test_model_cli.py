# SPDX-License-Identifier: Apache-2.0
"""``coperceive model ...`` through ``coperceive.cli.main`` with the fake plugin."""

from __future__ import annotations

import json
from dataclasses import replace
from importlib import metadata
from pathlib import Path

import pytest
from coperceive.adapters.ingest import manifest_sha256
from coperceive.adapters.registry import resolve_adapter
from coperceive.cli import main
from coperceive.evaluation.predictions import read_run_meta
from coperceive.models import registry
from coperceive.store import write_scene

from tests.cooperative import cooperative_scene
from tests.fake_model_plugin import MANIFEST as FAKE
from tests.test_model_spec import _fake_entry_points  # pyright: ignore[reportPrivateUsage]


@pytest.fixture
def scenes(tmp_path: Path) -> Path:
    root = tmp_path / "scenes"
    write_scene(replace(cooperative_scene(), scene_id="coop"), root / "coop")
    return root


def _run_args(scenes: Path, out: Path, run_id: str = "r1", *extra: str) -> list[str]:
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
        run_id,
        *extra,
    ]


def test_model_list(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(metadata, "entry_points", _fake_entry_points)
    registry.clear_cache()
    main(["model", "list"])
    out = capsys.readouterr().out
    assert "fake" in out and "entry-point" in out
    registry.clear_cache()


def test_model_list_json_names_each_manifest_by_path(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The app reads ``model list --json``: an entry point's manifest is a resolved path,
    never the ``module:ATTR`` text the plain listing prints, with what each model needs."""
    monkeypatch.setattr(metadata, "entry_points", _fake_entry_points)
    registry.clear_cache()
    main(["model", "list", "--json"])
    payload = json.loads(capsys.readouterr().out)
    registry.clear_cache()
    assert payload["format"] == "coperceive-model-list"
    assert payload["format_version"] == 1
    (plugin,) = payload["plugins"]
    assert plugin["name"] == "fake"
    assert plugin["location"] == "tests.fake_model_plugin:MANIFEST"
    assert plugin["manifest"] == str(FAKE.resolve())
    assert plugin["error"] is None
    assert plugin["modules"] == []
    assert plugin["models"]["default"] == {
        "gpu": False,
        "options": ["extra", "misbehave"],
        "cpus": 1,
        "memory_gb": 2,
        "transient_artifacts": [],
        "depends_on": [],
        "slurm_constraint": None,
        # plan_sbatch's --time estimate (time_limit) reads these; the app computes the same.
        "seconds_per_sample": 0.01,
        "staging_seconds": 0.0,
        "conversion_seconds": 0.0,
        # False: this fixture declares no inputs.raw, so a run needs no --raw-root.
        "raw_inputs": False,
        # None: the model has no checkpoint block, whatever its options are called.
        "checkpoint_option": None,
    }
    assert plugin["models"]["known-answer"]["options"] == ["offset_m", "scramble_labels"]


def test_model_list_json_reports_a_broken_entry_point_without_failing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from tests.test_model_spec import _FakeEntryPoint  # pyright: ignore[reportPrivateUsage]

    def entry_points(**kwargs: object) -> list[_FakeEntryPoint]:
        rows = [
            _FakeEntryPoint("fake", "coperceive.models", "tests.fake_model_plugin:MANIFEST"),
            _FakeEntryPoint("gone", "coperceive.models", "tests.fake_model_plugin:MISSING"),
        ]
        return [row for row in rows if kwargs.get("group") in (None, row.group)]

    monkeypatch.setattr(metadata, "entry_points", entry_points)
    registry.clear_cache()
    main(["model", "list", "--json"])
    payload = json.loads(capsys.readouterr().out)
    registry.clear_cache()
    by_name = {plugin["name"]: plugin for plugin in payload["plugins"]}
    assert by_name["fake"]["manifest"] == str(FAKE.resolve())
    assert by_name["gone"]["manifest"] is None
    assert by_name["gone"]["models"] == {}
    assert "gone" in by_name["gone"]["error"]


class _LoudEntryPoint:
    """An entry point whose import misbehaves: it raises, or it prints to stdout (through
    Python and through file descriptor 1, as a C extension would)."""

    group = "coperceive.models"

    def __init__(self, name: str, value: str, behaviour: str) -> None:
        self.name = name
        self.value = value
        self.behaviour = behaviour

    def load(self) -> object:
        import os

        if self.behaviour == "runtime":
            raise RuntimeError("CUDA is not available on the login node")
        if self.behaviour == "syntax":
            raise SyntaxError("invalid syntax (plugin.py, line 3)")
        if self.behaviour == "exit":
            raise SystemExit("plugin gave up: no GPU on this node")
        if self.behaviour == "exit-code":
            raise SystemExit(3)
        if self.behaviour == "interrupt":
            raise KeyboardInterrupt
        print("plugin banner on stdout")
        os.write(1, b"raw fd-1 text from the plugin\n")
        return FAKE


def _entry_points_with(*extra: _LoudEntryPoint):  # noqa: ANN202
    from tests.test_model_spec import _FakeEntryPoint  # pyright: ignore[reportPrivateUsage]

    def entry_points(**kwargs: object) -> list[object]:
        rows: list[object] = [
            _FakeEntryPoint("fake", "coperceive.models", "tests.fake_model_plugin:MANIFEST"),
            *extra,
        ]
        return [row for row in rows if kwargs.get("group") in (None, "coperceive.models")]

    return entry_points


@pytest.mark.parametrize(
    ("behaviour", "reason"),
    [
        ("runtime", "CUDA is not available"),
        ("syntax", "invalid syntax"),
        ("exit", "plugin gave up: no GPU on this node"),
        ("exit-code", "SystemExit"),
    ],
)
def test_model_list_json_survives_a_plugin_that_raises_on_import(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    behaviour: str,
    reason: str,
) -> None:
    """One third-party plugin that raises anything while it is imported is that plugin's
    error, not the end of the listing: the app would otherwise list no models at all."""
    monkeypatch.setattr(
        metadata,
        "entry_points",
        _entry_points_with(_LoudEntryPoint("broken", "broken_plugin:MANIFEST", behaviour)),
    )
    registry.clear_cache()
    main(["model", "list", "--json"])
    payload = json.loads(capsys.readouterr().out)
    registry.clear_cache()
    by_name = {plugin["name"]: plugin for plugin in payload["plugins"]}
    assert by_name["fake"]["manifest"] == str(FAKE.resolve())
    assert by_name["broken"]["manifest"] is None
    assert by_name["broken"]["models"] == {}
    assert reason in by_name["broken"]["error"]


def test_model_list_json_lets_a_keyboard_interrupt_through(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ctrl-C while a plugin is imported stops the listing; only a plugin's own errors and
    its ``sys.exit`` are caught as that plugin's row."""
    monkeypatch.setattr(
        metadata,
        "entry_points",
        _entry_points_with(_LoudEntryPoint("stuck", "stuck_plugin:MANIFEST", "interrupt")),
    )
    registry.clear_cache()
    try:
        with pytest.raises(KeyboardInterrupt):
            main(["model", "list", "--json"])
    finally:
        registry.clear_cache()


def test_model_list_json_keeps_stdout_to_the_json_when_a_plugin_prints(
    monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    """What a plugin prints while it is imported goes to stderr, so stdout is exactly the
    JSON document the app parses."""
    monkeypatch.setattr(
        metadata, "entry_points", _entry_points_with(_LoudEntryPoint("fake2", "x:Y", "print"))
    )
    registry.clear_cache()
    main(["model", "list", "--json"])
    captured = capfd.readouterr()
    registry.clear_cache()
    payload = json.loads(captured.out)
    assert [plugin["name"] for plugin in payload["plugins"]] == ["fake", "fake2"]
    assert "plugin banner on stdout" in captured.err
    assert "raw fd-1 text from the plugin" in captured.err


def test_model_list_json_refuses_a_manifest_named_unlike_its_entry_point(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """``resolve_manifest`` refuses an entry point whose manifest has another name; the
    listing must not offer the app a manifest ``model run`` would then refuse."""
    from tests.test_model_spec import _FakeEntryPoint  # pyright: ignore[reportPrivateUsage]

    def entry_points(**kwargs: object) -> list[_FakeEntryPoint]:
        rows = [_FakeEntryPoint("other", "coperceive.models", "tests.fake_model_plugin:MANIFEST")]
        return [row for row in rows if kwargs.get("group") in (None, row.group)]

    monkeypatch.setattr(metadata, "entry_points", entry_points)
    registry.clear_cache()
    main(["model", "list", "--json"])
    payload = json.loads(capsys.readouterr().out)
    registry.clear_cache()
    (plugin,) = payload["plugins"]
    assert plugin["manifest"] is None
    assert plugin["models"] == {}
    assert "'fake'" in plugin["error"]


def test_model_list_json_carries_the_resources_and_closure_the_job_needs(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The app writes --cpus-per-task/--mem and the work copy-home filter as plan_sbatch
    does, so the listing carries each model's cpus, memory, transient artefacts and the
    models it depends on."""
    monkeypatch.setattr(metadata, "entry_points", _fake_entry_points)
    registry.clear_cache()
    main(["model", "list", "--json"])
    payload = json.loads(capsys.readouterr().out)
    registry.clear_cache()
    model = payload["plugins"][0]["models"]["default"]
    assert model["cpus"] == 1
    assert model["memory_gb"] == 2
    assert model["transient_artifacts"] == []
    assert model["depends_on"] == []
    # plan_sbatch writes resources.slurm_constraint as #SBATCH --constraint; none here.
    assert model["slurm_constraint"] is None


def test_model_inspect(capsys: pytest.CaptureFixture[str]) -> None:
    main(["model", "inspect", "--manifest", str(FAKE)])
    out = capsys.readouterr().out
    assert "environment:" in out and "kind: current" in out
    assert out.strip().splitlines()[-1].startswith("interpreter: /")


def test_model_check_exits_zero(capsys: pytest.CaptureFixture[str]) -> None:
    main(["model", "check", "--manifest", str(FAKE), "--model", "default"])
    out = capsys.readouterr().out
    assert "check fake:" in out and " 0 fail" in out


def test_model_check_fails_exit_1(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as caught:
        main(
            [
                "model",
                "check",
                "--manifest",
                str(FAKE),
                "--model",
                "default",
                "--option",
                "misbehave=stray-stdout",
            ]
        )
    assert caught.value.code == 1
    assert "fail" in capsys.readouterr().out


def test_run_then_eval_chain(
    scenes: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "predictions"
    main(_run_args(scenes, out))
    text = capsys.readouterr().out
    assert f"wrote {out / 'r1'}" in text
    assert "scene coop: 7 frames, 0 cached, 10 boxes" in text
    assert "scenes 1 frames 7 cached 0 boxes 10" in text
    main(["eval", "run", "r1", "--root", str(scenes), "--predictions", str(out)])
    assert "evaluated 1" in capsys.readouterr().out
    main(["eval", "report", "r1", "--root", str(scenes), "--predictions", str(out)])
    assert "coop" in capsys.readouterr().out
    provenance = read_run_meta(out, "r1").provenance
    assert provenance is not None and provenance["status"] == "complete"


def test_existing_run_needs_force(
    scenes: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "predictions"
    main(_run_args(scenes, out))
    capsys.readouterr()
    with pytest.raises(SystemExit) as caught:
        main(_run_args(scenes, out))
    assert caught.value.code == 1
    assert "use --force" in capsys.readouterr().err
    main(_run_args(scenes, out, "r1", "--force"))
    assert "1 cached" in capsys.readouterr().out


def test_a_run_on_scenes_prepared_with_earlier_rules_says_so(
    scenes: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    marker = {"adapter": "opv2v", "manifest_sha256": "0" * 64}
    (scenes / "coop" / "COMPLETE.json").write_text(json.dumps(marker), encoding="utf-8")
    out = tmp_path / "predictions"
    main(_run_args(scenes, out))
    captured = capsys.readouterr()
    assert "scene coop: 7 frames, 0 cached, 10 boxes" in captured.out  # the run is made
    (line,) = [line for line in captured.err.splitlines() if "conversion rules" in line]
    assert line.startswith("warning: scenes of this run were prepared with other conversion rules")
    assert "LiDAR intensity 0 for every point" in line and "a new --run-id" in line

    current = manifest_sha256(resolve_adapter("opv2v"))
    marker["manifest_sha256"] = str(current)
    (scenes / "coop" / "COMPLETE.json").write_text(json.dumps(marker), encoding="utf-8")
    main(_run_args(scenes, out, "r2"))
    assert "conversion rules" not in capsys.readouterr().err


def test_unknown_plugin_lists_known(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(metadata, "entry_points", _fake_entry_points)
    registry.clear_cache()
    with pytest.raises(SystemExit) as caught:
        main(["model", "inspect", "nope"])
    assert caught.value.code == 1
    assert "known:" in capsys.readouterr().err
    registry.clear_cache()


def test_bad_option_named(scenes: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as caught:
        main(_run_args(scenes, tmp_path / "p", "r1", "--option", "bogus=1"))
    assert caught.value.code == 1
    assert "bogus" in capsys.readouterr().err


def test_timeout_exits_4(scenes: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "predictions"
    with pytest.raises(SystemExit) as caught:
        main(_run_args(scenes, out, "r1", "--option", "misbehave=sleep", "--run-timeout", "0.5"))
    assert caught.value.code == 4
    assert "timeout" in capsys.readouterr().err
    provenance = read_run_meta(out, "r1").provenance
    assert provenance is not None and provenance["status"] == "partial"


def test_protocol_violation_exits_3(
    scenes: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as caught:
        main(_run_args(scenes, tmp_path / "p", "r1", "--option", "misbehave=stray-stdout"))
    assert caught.value.code == 3
    assert "plugin_error" in capsys.readouterr().err


def test_cache_prune_prints_count(
    scenes: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "predictions"
    main(_run_args(scenes, out))
    capsys.readouterr()
    main(["model", "cache", "prune", "--out", str(out), "--run-id", "r1"])
    assert capsys.readouterr().out.strip() == "pruned 1"
    main(["model", "cache", "prune", "--out", str(out)])
    assert capsys.readouterr().out.strip() == "pruned 0"


def test_model_inspect_prints_raw_templates_as_text(capsys: pytest.CaptureFixture[str]) -> None:
    """A manifest with raw templates (the Griffin plugin) dumps cleanly: templates as text."""
    griffin = (
        Path(__file__).resolve().parents[1]
        / "plugins"
        / "griffin"
        / "coperceive_griffin_model"
        / "model.yaml"
    )
    main(["model", "inspect", "--manifest", str(griffin)])
    out = capsys.readouterr().out
    assert "- vehicle-side/pose/{frame:06d}.json" in out
    assert "frozenset" not in out and "checkpoint_md5: 1201f5692e390a75e5b5ab0efa0cae19" in out
    assert out.strip().splitlines()[-1].startswith("interpreter:")


def test_run_tolerates_progress_before_configured(
    scenes: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Through the full command, not only the conformance check (GPU job 629276)."""
    out = tmp_path / "predictions"
    main(_run_args(scenes, out, "r1", "--option", "misbehave=progress-first"))
    text = capsys.readouterr().out
    assert f"wrote {out / 'r1'}" in text and "scene coop: 7 frames" in text
    assert read_run_meta(out, "r1").provenance is not None
