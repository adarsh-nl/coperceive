# SPDX-License-Identifier: Apache-2.0
"""``coperceive model package``: one checkpoint of a training run as the archive a model run
loads, its provenance file, the train block's ``writes.package``, and the note an
experiment's plan prints for a packaged checkpoint.

The runs are the tests' fake trainer's, trained here; the checkpoints that are zip
archives are written by the tests. Every value is invented.
"""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from coperceive.cli import main
from coperceive.models.package import (
    PackageError,
    archive_name,
    package_checkpoint,
    provenance_note,
    provenance_path,
)
from coperceive.models.spec import (
    Manifest,
    ModelSpecError,
    TrainPackage,
    load_manifest,
    parse_manifest,
)

from tests.fake_trainer import MANIFEST as FAKE

REPO = Path(__file__).resolve().parents[1]
OPENCOOD = REPO / "plugins" / "opencood" / "coperceive_opencood_model" / "model.yaml"
EVENTS = "events.out.tfevents.1700000000.machine-a"


def _payload() -> dict[str, Any]:
    return cast(dict[str, Any], yaml.safe_load(FAKE.read_text(encoding="utf-8")))


def _manifest(**package: object) -> Manifest:
    payload = _payload()
    payload["train"]["writes"]["package"] = package
    return parse_manifest(payload, source=FAKE)


def _train(tmp_path: Path, scores: str = "0.5,0.9,0.7") -> Path:
    """Train the fake trainer here for three epochs; the folder that holds the run."""
    config = tmp_path / "train.cfg"
    config.write_text(f"iterations=2\nscores={scores}\n", encoding="utf-8")
    for name in ("train", "validate"):
        (tmp_path / name).mkdir()
    out = tmp_path / "runs"
    main(
        [
            "model",
            "train",
            "--manifest",
            str(FAKE),
            f"--out={out}",
            "--run-id=r1",
            f"--config={config}",
            f"--train-root={tmp_path / 'train'}",
            f"--validate-root={tmp_path / 'validate'}",
            "--epochs=3",
        ]
    )
    (out / "r1" / EVENTS).write_bytes(b"\x00event")
    return out


def _members(archive: Path) -> list[str]:
    with zipfile.ZipFile(archive) as bundle:
        return bundle.namelist()


def test_the_best_checkpoint_is_packaged_with_the_named_files_only(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = _train(tmp_path)
    capsys.readouterr()
    argv = ["model", "package", "--manifest", str(FAKE), f"--out={out}", "--run-id=r1"]
    main([*argv, f"--to={tmp_path / 'packed'}"])
    printed = capsys.readouterr().out
    archive = tmp_path / "packed" / "r1-ckpt-2.zip"
    assert archive.name == archive_name("r1", "ckpt-2.bin")
    # The checkpoint of the best validation score (0.9, higher is better) and data.json, the
    # one file the train block names; not the log, the curve file or the event file.
    assert _members(archive) == ["data.json", "ckpt-2.bin"]
    with zipfile.ZipFile(archive) as bundle:
        assert bundle.read("ckpt-2.bin") == (out / "r1" / "ckpt-2.bin").read_bytes()
        assert all(item.date_time == (1980, 1, 1, 0, 0, 0) for item in bundle.infolist())
    document = json.loads(provenance_path(archive).read_text(encoding="utf-8"))
    data = archive.read_bytes()
    assert document["archive"] == {
        "file_name": "r1-ckpt-2.zip",
        "size_bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "md5": hashlib.md5(data, usedforsecurity=False).hexdigest(),
        "members": ["data.json", "ckpt-2.bin"],
    }
    checkpoint = (out / "r1" / "ckpt-2.bin").read_bytes()
    assert document["checkpoint"] == {
        "file_name": "ckpt-2.bin",
        "epoch": 2,
        "size_bytes": len(checkpoint),
        "sha256": hashlib.sha256(checkpoint).hexdigest(),
        "validation": 0.9,
    }
    assert (document["chosen"], document["plugin"], document["model"]) == (
        "best",
        "faketrain",
        "default",
    )
    assert (document["experiment_id"], document["job_id"]) == (None, None)  # model train's run
    assert str(tmp_path) not in json.dumps(document)  # no path
    assert "best, validation score 0.9 at epoch 2" in printed
    assert f"--option checkpoint={archive}" in printed
    block = json.loads(printed.split("the experiment's checkpoint block: ")[1].splitlines()[0])
    assert block == {
        "file_name": "r1-ckpt-2.zip",
        "md5": document["archive"]["md5"],
        "sha256": document["archive"]["sha256"],
        "size_bytes": len(data),
    }


def test_the_same_checkpoint_gives_the_same_archive_bytes(tmp_path: Path) -> None:
    out = _train(tmp_path)
    manifest = load_manifest(FAKE)
    first = package_checkpoint(manifest, out, "r1", tmp_path / "a", checkpoint="ckpt-1.bin")
    second = package_checkpoint(manifest, out, "r1", tmp_path / "b", checkpoint="ckpt-1.bin")
    assert first.archive.read_bytes() == second.archive.read_bytes()
    assert first.document["chosen"] == "named"


def test_a_missing_checkpoint_and_a_run_without_a_best_one_are_refused(tmp_path: Path) -> None:
    out = _train(tmp_path, scores="")
    manifest = load_manifest(FAKE)
    with pytest.raises(PackageError, match="no checkpoint file named 'ckpt-9.bin'"):
        package_checkpoint(manifest, out, "r1", tmp_path / "p", checkpoint="ckpt-9.bin")
    with pytest.raises(PackageError, match="has no best checkpoint: no checkpoint has a valid"):
        package_checkpoint(manifest, out, "r1", tmp_path / "p")
    with pytest.raises(PackageError, match="is not a folder"):
        package_checkpoint(manifest, out, "r2", tmp_path / "p")
    assert not (tmp_path / "p").exists() or not any((tmp_path / "p").iterdir())


def test_a_checkpoint_that_is_not_whole_is_refused(tmp_path: Path) -> None:
    out = _train(tmp_path)
    manifest = _manifest(files=["data.json"], checkpoint_format="zip")
    run = out / "r1"
    whole = run / "whole.zip"
    with zipfile.ZipFile(whole, "w") as bundle:
        bundle.writestr("archive/data.pkl", b"invented bytes " * 64)
    (run / "ckpt-1.bin").write_bytes(whole.read_bytes())
    (run / "ckpt-2.bin").write_bytes(whole.read_bytes()[:-30])  # cut off before its end
    (run / "ckpt-3.bin").write_bytes(b"")
    packed = package_checkpoint(manifest, out, "r1", tmp_path / "p", checkpoint="ckpt-1.bin")
    assert _members(packed.archive) == ["data.json", "ckpt-1.bin"]
    with pytest.raises(PackageError, match="is not a whole checkpoint.*does not read as one"):
        package_checkpoint(manifest, out, "r1", tmp_path / "p", checkpoint="ckpt-2.bin")
    with pytest.raises(PackageError, match="is empty"):
        package_checkpoint(manifest, out, "r1", tmp_path / "p", checkpoint="ckpt-3.bin")
    damaged = bytearray(whole.read_bytes())
    damaged[damaged.index(b"invented")] ^= 0xFF
    (run / "ckpt-2.bin").write_bytes(bytes(damaged))
    with pytest.raises(PackageError, match="does not match its checksum"):
        package_checkpoint(manifest, out, "r1", tmp_path / "p", checkpoint="ckpt-2.bin")
    assert sorted(item.name for item in (tmp_path / "p").iterdir()) == [
        "r1-ckpt-1.provenance.json",
        "r1-ckpt-1.zip",
    ]


def test_nothing_is_written_over_and_a_plugin_without_a_package_block_is_refused(
    tmp_path: Path,
) -> None:
    out = _train(tmp_path)
    manifest = load_manifest(FAKE)
    packed = package_checkpoint(manifest, out, "r1", tmp_path / "p")
    before = packed.archive.read_bytes()
    with pytest.raises(PackageError, match="never writes over a file"):
        package_checkpoint(manifest, out, "r1", tmp_path / "p")
    assert packed.archive.read_bytes() == before
    payload = _payload()
    del payload["train"]["writes"]["package"]
    plain = parse_manifest(payload, source=FAKE)
    with pytest.raises(PackageError, match="has no writes.package"):
        package_checkpoint(plain, out, "r1", tmp_path / "q")
    (out / "r1" / "data.json").unlink()
    with pytest.raises(PackageError, match="data.json is missing or not a plain file"):
        package_checkpoint(manifest, out, "r1", tmp_path / "q", checkpoint="ckpt-1.bin")


def test_reuse_takes_the_archive_of_the_same_checkpoint_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out, to = _train(tmp_path), tmp_path / "p"
    argv = ["model", "package", f"--manifest={FAKE}", f"--out={out}", "--run-id=r1"]
    argv += ["--checkpoint=ckpt-1.bin", f"--to={to}", "--reuse"]
    capsys.readouterr()
    main(argv)
    first = capsys.readouterr().out.splitlines()
    assert first[0] == f"wrote {to / 'r1-ckpt-1.zip'}"
    files = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in to.iterdir()}
    main(argv)
    second = capsys.readouterr().out.splitlines()
    assert second[:2] == [
        f"reused {to / 'r1-ckpt-1.zip'}",
        f"reused {to / 'r1-ckpt-1.provenance.json'}",
    ]
    assert second[2] == (
        "already packaged: ckpt-1.bin (epoch 1) of run r1: named, named with --checkpoint"
    )
    assert second[3:] == first[3:]  # how to use it, and the experiment's block
    assert {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in to.iterdir()} == files


@pytest.mark.parametrize("changed", ["checkpoint", "file", "archive", "provenance", "gone", "run"])
def test_reuse_refuses_an_archive_that_is_not_this_checkpoints(
    changed: str, tmp_path: Path
) -> None:
    """The same file name is not enough: a training started again under the same run id, a
    changed config, a damaged archive or a provenance file of something else are refused, and
    the files stay as they are."""
    out, to = _train(tmp_path), tmp_path / "p"
    manifest = load_manifest(FAKE)
    packed = package_checkpoint(manifest, out, "r1", to, checkpoint="ckpt-1.bin", reuse=True)
    message = "does not hold the files the run folder has now"
    if changed == "checkpoint":  # the same size, another content
        path = out / "r1" / "ckpt-1.bin"
        path.write_bytes(b"y" * path.stat().st_size)
    elif changed == "file":
        path = out / "r1" / "data.json"
        assert path.read_text(encoding="utf-8") == "{}"  # the training folder is empty
        path.write_text('{"a": false}', encoding="utf-8")
    elif changed == "archive":
        data = bytearray(packed.archive.read_bytes())
        data[60] ^= 0xFF
        packed.archive.write_bytes(bytes(data))
        message = "does not describe it as a package of run r1"
    elif changed == "provenance":
        packed.provenance.write_text("[]", encoding="utf-8")
        message = "does not describe it as a package of run r1"
    elif changed == "gone":
        packed.provenance.unlink()
        message = "is missing or not a plain file"
    else:
        document = json.loads(packed.provenance.read_text(encoding="utf-8"))
        packed.provenance.write_text(json.dumps({**document, "run_id": "r2"}), encoding="utf-8")
        message = "does not describe it as a package of run r1"
    before = {path: path.read_bytes() for path in to.iterdir()}
    with pytest.raises(PackageError, match=message):
        package_checkpoint(manifest, out, "r1", to, checkpoint="ckpt-1.bin", reuse=True)
    assert {path: path.read_bytes() for path in to.iterdir()} == before


def test_the_package_block_is_checked_when_the_manifest_is_read() -> None:
    opencood = load_manifest(OPENCOOD).train
    assert opencood is not None
    assert opencood.package == TrainPackage(files=("config.yaml",), checkpoint_format="zip")
    cases: list[tuple[dict[str, object], str]] = [
        ({"files": ["../config.yaml"]}, "expected a file name"),
        ({"files": ["a.yaml", "a.yaml"]}, "named twice"),
        ({"files": [], "checkpoint_format": "tar"}, "expected one of zip"),
        ({"files": [], "other": 1}, "other"),
    ]
    for package, message in cases:
        with pytest.raises(ModelSpecError, match=message):
            _manifest(**package)


def test_an_experiment_plan_names_where_a_packaged_checkpoint_came_from(tmp_path: Path) -> None:
    out = _train(tmp_path)
    packed = package_checkpoint(load_manifest(FAKE), out, "r1", tmp_path / "p")
    note = provenance_note(packed.archive)
    assert note is not None
    assert note.startswith("checkpoint r1-ckpt-2.zip was packaged from training run r1")
    assert "ckpt-2.bin of epoch 2, best, validation score 0.9" in note
    assert provenance_note(out / "r1" / "ckpt-1.bin") is None  # nothing beside it
    other = tmp_path / "p" / "r1-other.zip"
    other.write_bytes(b"PK")
    provenance_path(other).write_text(provenance_path(packed.archive).read_text("utf-8"), "utf-8")
    assert "describes another file" in (provenance_note(other) or "")


def test_a_checkpoint_member_of_an_unknown_compression_method_is_refused(tmp_path: Path) -> None:
    """The standard library cannot read such a member (it raises NotImplementedError): the
    checkpoint is refused as not whole, not with a traceback."""
    out = _train(tmp_path)
    manifest = _manifest(files=["data.json"], checkpoint_format="zip")
    whole = tmp_path / "whole.zip"
    with zipfile.ZipFile(whole, "w") as bundle:
        bundle.writestr("archive/data.pkl", b"invented bytes " * 64)
    data = bytearray(whole.read_bytes())
    method = (77).to_bytes(2, "little")  # a method the standard library does not know
    data[8:10] = method  # the local header's method
    central = data.index(b"PK\x01\x02")
    data[central + 10 : central + 12] = method  # the central directory's
    (out / "r1" / "ckpt-1.bin").write_bytes(bytes(data))
    with pytest.raises(PackageError, match="is not a whole checkpoint.*does not read as one"):
        package_checkpoint(manifest, out, "r1", tmp_path / "p", checkpoint="ckpt-1.bin")
    assert not (tmp_path / "p").exists() or not any((tmp_path / "p").iterdir())


@pytest.mark.parametrize(
    ("where", "key", "value"),
    [
        (None, "run_id", "r1\nnote: a line the plan never wrote"),
        (None, "experiment_id", "exp-0\rx"),
        (None, "chosen", "best\n"),
        (None, "reason", "chosen\x1b[2Kby hand"),
        ("checkpoint", "file_name", "ckpt-2.bin\nsubmit it"),
        ("checkpoint", "epoch", "2\n"),
        ("archive", "sha256", "ab\n" * 3),
    ],
)
def test_a_provenance_value_out_of_its_format_never_reaches_the_plan(
    where: str | None, key: str, value: object, tmp_path: Path
) -> None:
    """The note is printed above the job script the user reads before submitting: a value
    that is not in its own format (a line break, a control character) is never copied
    into it."""
    out = _train(tmp_path)
    packed = package_checkpoint(load_manifest(FAKE), out, "r1", tmp_path / "p")
    path = provenance_path(packed.archive)
    document = json.loads(path.read_text(encoding="utf-8"))
    (document if where is None else document[where])[key] = value
    path.write_text(json.dumps(document), encoding="utf-8")
    note = provenance_note(packed.archive)
    assert note == f"{path.name} beside the checkpoint is not a provenance file of model package"
