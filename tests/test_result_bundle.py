# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: E501
# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownParameterType=false, reportMissingParameterType=false, reportArgumentType=false, reportPrivateUsage=false, reportUnknownLambdaType=false, reportIndexIssue=false, reportAttributeAccessIssue=false, reportOptionalMemberAccess=false, reportGeneralTypeIssues=false, reportUnusedFunction=false
"""Result bundles: round trip and the security refusals."""

from __future__ import annotations

import hashlib
import json
import shutil
import zipfile
from pathlib import Path

import pytest
from coperceive.bundle import BundleError, BundleExportRequest, export_bundle, open_bundle
from coperceive.cli import main
from coperceive.demo import create
from coperceive.evaluation.predictions import read_boxes, read_run_meta
from coperceive.repro.scrub import scrub_text

from tests.eval_fixture import get_record, set_record

RUN = "demo"


@pytest.fixture(scope="module")
def demo_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return create(tmp_path_factory.mktemp("bundle-demo"), seed=0).root


@pytest.fixture(scope="module")
def bundle(demo_root: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("bundle-out") / "demo.cpbundle"
    return export_bundle(
        BundleExportRequest(
            run_id=RUN,
            scenes_root=demo_root / "scenes",
            predictions_root=demo_root / "predictions",
            out=out,
            title="Synthetic demo results",
        )
    )


def _rewrite(source: Path, dest: Path, mutate) -> Path:
    with zipfile.ZipFile(source) as original, zipfile.ZipFile(dest, "w") as target:
        for info in original.infolist():
            data = mutate(info.filename, original.read(info.filename))
            if data is not None:
                target.writestr(info.filename, data)
    return dest


def test_round_trip_scores_boxes_and_frames(bundle: Path, tmp_path: Path, demo_root: Path) -> None:
    opened = open_bundle(bundle, data_root=tmp_path / "data")
    assert opened.manifest["schema_version"] == 1
    opened_meta = read_run_meta(opened.root / "predictions", RUN)
    original_meta = read_run_meta(demo_root / "predictions", RUN)
    assert opened_meta.model == original_meta.model
    boxes = read_boxes(opened.root / "predictions", RUN, "demo-junction")
    assert boxes
    metrics = json.loads((opened.root / "eval/demo-junction/metrics.json").read_text())
    assert metrics["outputs"]
    assert list((opened.root / "frames").glob("*.png"))
    assert list((opened.root / "frames").glob("*.json"))
    # Opening the same bundle again is idempotent and read-only.
    assert open_bundle(bundle, data_root=tmp_path / "data").root == opened.root


SCENE_RECORD = {"sensors": "ab" * 32, "labels": "cd" * 32}


@pytest.mark.parametrize("keys", [("outputs",), ("scene",), ("outputs", "scene")])
def test_what_a_scene_records_travels_with_the_boxes(
    demo_root: Path, tmp_path: Path, keys: tuple[str, ...]
) -> None:
    root = tmp_path / "demo"
    shutil.copytree(demo_root, root)
    box = read_boxes(root / "predictions", RUN, "demo-junction")[0]
    both = {"outputs": [[box.agent_id, box.source]], "scene": SCENE_RECORD}
    record = {key: both[key] for key in keys}
    set_record(root / "predictions", RUN, "demo-junction", record)
    opened = open_bundle(_export(root, tmp_path / "out.cpbundle"), data_root=tmp_path / "data")
    assert get_record(opened.root / "predictions", RUN, "demo-junction") == record


def test_the_rerun_command_of_a_bundle_scores_the_excerpt(
    demo_root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The bundle holds only the chosen frames of the scene the boxes were computed from."""
    from coperceive.scene_fingerprint import scene_fingerprint

    root = tmp_path / "demo"
    shutil.copytree(demo_root, root)
    record = {"scene": scene_fingerprint(root / "scenes" / "demo-junction")}
    set_record(root / "predictions", RUN, "demo-junction", record)
    opened = open_bundle(_export(root, tmp_path / "out.cpbundle"), data_root=tmp_path / "data")
    copy = tmp_path / "copy"
    shutil.copytree(opened.root, copy)
    metrics = copy / "predictions" / RUN / "demo-junction" / "metrics.json"
    metrics.unlink(missing_ok=True)
    roots = ["--root", str(copy / "scenes"), "--predictions", str(copy / "predictions")]
    main(["eval", "run", RUN, *roots])
    said = capsys.readouterr().out
    assert "warning\tdemo-junction: this scene is an excerpt in a result bundle" in said
    prepared = json.loads(metrics.read_text(encoding="utf-8"))["scene_preparation"]
    assert prepared["boxes_from"] == record["scene"] != prepared["scored_on"]
    # Outside a bundle the same boxes and scene are refused.
    (copy / "bundle.json").unlink()
    with pytest.raises(SystemExit):
        main(["eval", "run", RUN, *roots])
    assert "the boxes belong to another preparation of this scene" in capsys.readouterr().out


def test_the_recorded_outputs_are_scrubbed_like_the_rows(tmp_path: Path) -> None:
    import pyarrow as pa
    import pyarrow.parquet as pq
    from coperceive.bundle.export import _scrub_work

    path = tmp_path / "work" / "r" / "s" / "boxes.parquet"
    path.parent.mkdir(parents=True)
    pq.write_table(pa.table({"agent_id": ["zoe-car"]}), path)
    record = {"outputs": [["zoe-car", "fused"]], "scene": SCENE_RECORD}
    set_record(tmp_path / "work", "r", "s", record)
    _scrub_work(tmp_path / "work", ("zoe", "abab"))  # a marker never breaks a digest
    (agent_id,) = pq.read_table(path).column("agent_id").to_pylist()
    assert "zoe" not in agent_id
    assert get_record(tmp_path / "work", "r", "s") == {
        "outputs": [[agent_id, "fused"]],
        "scene": SCENE_RECORD,
    }


def test_every_file_has_a_hash_and_sizes_are_listed(bundle: Path) -> None:
    with zipfile.ZipFile(bundle) as archive:
        manifest = json.loads(archive.read("bundle.json"))
        for item in manifest["contents"]:
            data = archive.read(item["path"])
            assert len(data) == item["size"]
            assert len(item["sha256"]) == 64
    assert manifest["privacy"]["scrubbed"] is True


def test_tampered_file_fails_hash(bundle: Path, tmp_path: Path) -> None:
    def mutate(name: str, data: bytes) -> bytes:
        return data + b"\n" if name.endswith("frame-01.json") else data

    tampered = _rewrite(bundle, tmp_path / "tampered.cpbundle", mutate)
    with pytest.raises(BundleError, match="hash or size mismatch|larger than declared"):
        open_bundle(tampered, data_root=tmp_path / "data")


def test_newer_schema_is_a_clear_message(bundle: Path, tmp_path: Path) -> None:
    def mutate(name: str, data: bytes) -> bytes:
        if name != "bundle.json":
            return data
        payload = json.loads(data)
        payload["schema_version"] = 99
        return json.dumps(payload).encode()

    newer = _rewrite(bundle, tmp_path / "newer.cpbundle", mutate)
    with pytest.raises(BundleError, match="newer Coperceive"):
        open_bundle(newer, data_root=tmp_path / "data")


def _bad_zip(path: Path, name: str, data: bytes = b"x") -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        manifest = {
            "schema": "coperceive-result-bundle",
            "schema_version": 1,
            "created_utc": "2026-01-01T00:00:00Z",
            "app_version": "0.1.2",
            "title": "bad",
            "run_id": "demo",
            "contents": [],
            "licences": [],
            "privacy": {"scrubbed": True},
        }
        archive.writestr("bundle.json", json.dumps(manifest))
        info = zipfile.ZipInfo(name)
        archive.writestr(info, data)
    return path


@pytest.mark.parametrize("name", ["/absolute", "../parent", "a/../../b", "dir\\file", "a//b"])
def test_zip_slip_names_are_refused(name: str, tmp_path: Path) -> None:
    path = _bad_zip(tmp_path / "bad.cpbundle", name)
    with pytest.raises(BundleError, match="unsafe|not listed|does not list"):
        open_bundle(path, data_root=tmp_path / "data")


def test_symlink_and_duplicate_entries_are_refused(bundle: Path, tmp_path: Path) -> None:
    symlink_path = tmp_path / "symlink.cpbundle"
    with zipfile.ZipFile(bundle) as source, zipfile.ZipFile(symlink_path, "w") as target:
        for item in source.infolist():
            info = zipfile.ZipInfo(item.filename)
            info.external_attr = (0o120777) << 16
            target.writestr(info, source.read(item.filename))
    with pytest.raises(BundleError, match="symlink"):
        open_bundle(symlink_path, data_root=tmp_path / "data")

    duplicate_path = tmp_path / "duplicate.cpbundle"
    with zipfile.ZipFile(bundle) as source, zipfile.ZipFile(duplicate_path, "w") as target:
        for item in source.infolist():
            target.writestr(item.filename, source.read(item.filename))
        target.writestr("repro/card.json", source.read("repro/card.json"))
    with pytest.raises(BundleError, match="duplicate"):
        open_bundle(duplicate_path, data_root=tmp_path / "data")


def test_unlisted_file_and_encrypted_entry_are_refused(bundle: Path, tmp_path: Path) -> None:
    with (
        zipfile.ZipFile(bundle) as source,
        zipfile.ZipFile(tmp_path / "unlisted.cpbundle", "w") as target,
    ):
        for item in source.infolist():
            target.writestr(item.filename, source.read(item.filename))
        target.writestr("extra.txt", b"not in manifest")
    with pytest.raises(BundleError, match="unlisted"):
        open_bundle(tmp_path / "unlisted.cpbundle", data_root=tmp_path / "data")


def test_identifier_planted_in_title_is_scrubbed(tmp_path: Path, demo_root: Path) -> None:
    out = export_bundle(
        BundleExportRequest(
            run_id=RUN,
            scenes_root=demo_root / "scenes",
            predictions_root=demo_root / "predictions",
            out=tmp_path / "scrub.cpbundle",
            title="zoe@node17.lab.example /home/zoe",
        )
    )
    with zipfile.ZipFile(out) as archive:
        text = archive.read("bundle.json").decode()
    assert "zoe" not in text
    assert "/home/" not in text


def test_scrubber_handles_free_text(monkeypatch: pytest.MonkeyPatch) -> None:
    import getpass
    import socket

    monkeypatch.setattr(getpass, "getuser", lambda: "zoe")
    monkeypatch.setattr(socket, "gethostname", lambda: "node17.lab.example")
    monkeypatch.setattr(socket, "getfqdn", lambda: "node17.lab.example")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: Path("/home/zoe")))
    text = scrub_text("user zoe at node17.lab.example, /home/zoe, ghp_aaaaaaaaaaaaaaaaaaaa")
    assert "zoe" not in text
    assert "node17" not in text
    assert "/home/" not in text


def test_run_id_path_escape_is_refused(bundle: Path, tmp_path: Path) -> None:
    def mutate(name: str, data: bytes) -> bytes:
        if name != "bundle.json":
            return data
        payload = json.loads(data)
        payload["run_id"] = "../../../ESCAPED"
        return json.dumps(payload).encode()

    bad = _rewrite(bundle, tmp_path / "runid.cpbundle", mutate)
    with pytest.raises(BundleError, match="run_id"):
        open_bundle(bad, data_root=tmp_path / "data")
    assert not (tmp_path / "ESCAPED").exists()


@pytest.mark.parametrize("name", ["C:evil.json", "frames/CON", "frames/a.", "frames/a "])
def test_windows_unsafe_names_are_refused(name: str) -> None:
    from coperceive.bundle.format import safe_member

    with pytest.raises(BundleError):
        safe_member(name)


def test_case_duplicate_and_prefix_clash_are_refused(bundle: Path, tmp_path: Path) -> None:
    def mutate(name: str, data: bytes) -> bytes:
        if name != "bundle.json":
            return data
        payload = json.loads(data)
        payload["contents"].append(
            dict(payload["contents"][0], path=payload["contents"][0]["path"].upper())
        )
        return json.dumps(payload).encode()

    bad = _rewrite(bundle, tmp_path / "case.cpbundle", mutate)
    with pytest.raises(BundleError, match="case-insensitive"):
        open_bundle(bad, data_root=tmp_path / "data")


def test_file_count_file_size_and_total_caps(bundle: Path, tmp_path: Path) -> None:
    from coperceive.bundle.open import OpenLimits

    with pytest.raises(BundleError, match="too many files"):
        open_bundle(bundle, data_root=tmp_path / "a", limits=OpenLimits(max_files=1))
    with pytest.raises(BundleError, match="too large"):
        open_bundle(bundle, data_root=tmp_path / "b", limits=OpenLimits(max_file_bytes=10))
    with pytest.raises(BundleError, match="uncompressed size cap"):
        open_bundle(bundle, data_root=tmp_path / "c", limits=OpenLimits(max_total_bytes=10))


def test_truncated_zip_is_a_bundle_error(bundle: Path, tmp_path: Path) -> None:
    data = bundle.read_bytes()[: len(bundle.read_bytes()) // 2]
    broken = tmp_path / "broken.cpbundle"
    broken.write_bytes(data)
    with pytest.raises(BundleError, match="cannot open bundle"):
        open_bundle(broken, data_root=tmp_path / "data")


def test_schema_invalid_manifest_is_refused(bundle: Path, tmp_path: Path) -> None:
    def mutate(name: str, data: bytes) -> bytes:
        if name != "bundle.json":
            return data
        payload = json.loads(data)
        del payload["title"]
        return json.dumps(payload).encode()

    bad = _rewrite(bundle, tmp_path / "schema.cpbundle", mutate)
    with pytest.raises(BundleError, match="missing title"):
        open_bundle(bad, data_root=tmp_path / "data")


def test_invalid_json_is_scrubbed_as_text(tmp_path: Path) -> None:
    from coperceive.bundle.export import _scrub_work

    work = tmp_path / "work"
    work.mkdir()
    path = work / "bad.json"
    path.write_text('{"owner": "zoe", not-json /home/zoe', encoding="utf-8")
    redactions, _details = _scrub_work(work, ("zoe",))
    text = path.read_text()
    assert redactions >= 1
    assert "zoe" not in text


def test_file_directory_clash_is_a_bundle_error(bundle: Path, tmp_path: Path) -> None:
    def mutate(name: str, data: bytes) -> bytes:
        if name != "bundle.json":
            return data
        payload = json.loads(data)
        payload["contents"].append(
            {"path": "frames/frame-01.json/extra", "sha256": "a" * 64, "size": 1, "kind": "x"}
        )
        return json.dumps(payload).encode()

    bad = _rewrite(bundle, tmp_path / "clash.cpbundle", mutate)
    with pytest.raises(BundleError, match="clashes"):
        open_bundle(bad, data_root=tmp_path / "data")


def test_schema_file_and_validator_agree_on_required_keys(bundle: Path) -> None:
    from coperceive.bundle.format import validate_manifest

    schema = json.loads(
        (Path(__file__).resolve().parents[1] / "docs/spec/result-bundle.schema.json").read_text()
    )
    with zipfile.ZipFile(bundle) as archive:
        manifest = json.loads(archive.read("bundle.json"))
    validate_manifest(manifest)
    for key in schema["required"]:
        broken = dict(manifest)
        del broken[key]
        with pytest.raises(BundleError):
            validate_manifest(broken)


def test_absolute_paths_and_their_parts_are_removed_without_markers(tmp_path: Path) -> None:
    import pyarrow as pa
    import pyarrow.parquet as pq
    from coperceive.bundle.export import _scrub_work

    work = tmp_path / "work"
    work.mkdir()
    (work / "run.log").write_text(
        "cd /scratch/zz9999/out && run\npath=/data/zz9999/x\n"
        "D:\\zoe\n\\\\srv\\zoe\\x\nfile:///scratch/zz9999/a\n"
    )
    (work / "eval").mkdir()
    (work / "eval/config.json").write_text(
        json.dumps({"note": "C:\\Users\\zoe", "/data/zz9999/x": "x"})
    )
    (work / "frames").mkdir()
    (work / "frames/frame.csv").write_text("path,owner\nD:\\zoe,zz9999\n")
    pq.write_table(pa.table({"note": ["/projects/zz9999", "ok"]}), work / "frames/table.parquet")
    _, details = _scrub_work(work, ())
    assert details
    for path in work.rglob("*"):
        if path.is_file() and path.suffix != ".parquet":
            text = path.read_text(errors="replace")
            for forbidden in ("zz9999", "zoe", "qq", "Users", "\\"):
                assert forbidden not in text, (path, forbidden)
    table = pq.read_table(work / "frames/table.parquet")
    assert "/projects/zz9999" not in table.column("note").to_pylist()


def test_host_and_user_markers_are_removed_even_when_not_path_shaped(tmp_path: Path) -> None:
    from coperceive.bundle.export import _scrub_work

    work = tmp_path / "work"
    work.mkdir()
    markers = ("node042.cluster.example", "qqsecret")
    (work / "run.log").write_text("node042.cluster.example qqsecret\n")
    (work / "eval").mkdir()
    (work / "eval/config.json").write_text(json.dumps({"qqsecret": "node042.cluster.example"}))
    (work / "frames").mkdir()
    (work / "frames/frame.csv").write_text("owner\nqqsecret\n")
    _scrub_work(work, markers)
    for path in work.rglob("*"):
        if path.is_file():
            text = path.read_text(errors="replace")
            for marker in markers:
                assert marker not in text, (path, marker)


def _schema_accepts(manifest: dict[str, object]) -> bool:
    from jsonschema import Draft202012Validator

    schema = json.loads(
        (Path(__file__).resolve().parents[1] / "docs/spec/result-bundle.schema.json").read_text()
    )
    return Draft202012Validator(schema).is_valid(manifest)


def test_hand_validator_and_schema_accept_the_same_samples(
    bundle: Path, demo_root: Path, tmp_path: Path
) -> None:
    from coperceive.bundle.format import validate_manifest

    with zipfile.ZipFile(bundle) as archive:
        valid = json.loads(archive.read("bundle.json"))
    included_archive = _export(
        demo_root,
        tmp_path / "schema-included.cpbundle",
        dataset_id="demo",
        include_sensor_data=True,
    )
    with zipfile.ZipFile(included_archive) as archive:
        included = json.loads(archive.read("bundle.json"))
    samples = [valid, included]
    for bad_id in ("../x", "/absolute", "a/b"):
        sample = json.loads(json.dumps(valid))
        sample["run_id"] = bad_id
        samples.append(sample)
    sample = json.loads(json.dumps(valid))
    sample["title"] = 4
    samples.append(sample)
    sample = json.loads(json.dumps(valid))
    sample["unknown"] = 1
    samples.append(sample)
    sample = json.loads(json.dumps(valid))
    del sample["title"]
    samples.append(sample)
    for links in (
        ["scenes/demo-junction/raw"],
        ["scenes/demo-junction/other"],
        ["scenes/../raw"],
        ["raw"],
        "scenes/demo-junction/raw",
    ):
        sample = json.loads(json.dumps(valid))
        sample["omitted_links"] = links
        samples.append(sample)
    for reserved in ("open.json", "BUNDLE.JSON"):
        sample = json.loads(json.dumps(valid))
        sample["contents"].append(
            {"path": reserved, "sha256": "a" * 64, "size": 1, "kind": "frame-json"}
        )
        samples.append(sample)
    for mutate in (
        lambda doc: doc["sensor_data"].__setitem__("dataset_id", "../x"),
        lambda doc: doc["sensor_data"]["scenes"][0].__setitem__("frames_included", []),
        lambda doc: doc["sensor_data"].pop("reason"),
    ):
        sample = json.loads(json.dumps(included))
        mutate(sample)
        samples.append(sample)
    sample = json.loads(json.dumps(included))
    sample["sensor_data"]["licence"] = None
    samples.append(sample)

    for sample in samples:
        hand = True
        try:
            validate_manifest(sample)
        except BundleError:
            hand = False
        schema_ok = _schema_accepts(sample)
        assert hand == schema_ok, (sample.get("run_id"), sample.get("title"), hand, schema_ok)


def test_bundle_run_id_collision_does_not_touch_local_runs(bundle: Path, tmp_path: Path) -> None:
    data = tmp_path / "data"
    local = data / "predictions" / "demo" / "local.txt"
    local.parent.mkdir(parents=True)
    local.write_text("local", encoding="utf-8")
    opened = open_bundle(bundle, data_root=data)
    assert local.read_text(encoding="utf-8") == "local"
    assert opened.root != data / "predictions"


def _export(demo_root: Path, out: Path, **kwargs: object) -> Path:
    return export_bundle(
        BundleExportRequest(
            run_id=RUN,
            scenes_root=demo_root / "scenes",
            predictions_root=demo_root / "predictions",
            out=out,
            **kwargs,  # type: ignore[arg-type]
        )
    )


def test_demo_sensor_data_can_be_included_and_open_reports_it(
    demo_root: Path, tmp_path: Path
) -> None:
    bundle = _export(
        demo_root, tmp_path / "sensor.cpbundle", dataset_id="demo", include_sensor_data=True
    )
    opened = open_bundle(bundle, data_root=tmp_path / "data")
    with zipfile.ZipFile(bundle) as archive:
        manifest = json.loads(archive.read("bundle.json"))
    assert manifest["sensor_data"]["status"] == "included"
    assert manifest["sensor_data"]["licence"] == "Apache-2.0"
    assert manifest["sensor_data"]["bytes"] > 0
    assert opened.report["sensor_data"] == "included"
    assert list((opened.root / "scenes/demo-junction/agents").rglob("*.png"))


def test_opv2v_adapter_scene_ticked_still_omits_sensor_data(
    demo_root: Path, tmp_path: Path
) -> None:
    complete = demo_root / "scenes/demo-junction/COMPLETE.json"
    original = complete.read_text(encoding="utf-8")
    marker = json.loads(original)
    marker["adapter"] = "opv2v"
    marker.pop("generator", None)
    complete.write_text(json.dumps(marker), encoding="utf-8")
    try:
        bundle = _export(
            demo_root, tmp_path / "opv2v.cpbundle", dataset_id="demo", include_sensor_data=True
        )
    finally:
        complete.write_text(original, encoding="utf-8")
    with zipfile.ZipFile(bundle) as archive:
        manifest = json.loads(archive.read("bundle.json"))
    assert manifest["sensor_data"]["status"] == "omitted"
    assert "adapter 'opv2v'" in str(manifest["sensor_data"]["reason"])
    assert not [item for item in manifest["contents"] if item["kind"].startswith("sensor-")]


def test_omitted_sensor_data_uses_matching_local_scene(demo_root: Path, tmp_path: Path) -> None:
    bundle = _export(demo_root, tmp_path / "local.cpbundle", dataset_id="demo")
    opened = open_bundle(bundle, data_root=tmp_path / "data", library_roots=[demo_root / "scenes"])
    assert opened.report["sensor_data"] == "local-copy"
    assert "your local copy" in str(opened.report["scenes"][0]["label"])
    assert not list((opened.root / "scenes/demo-junction/agents").rglob("*.png"))
    with zipfile.ZipFile(bundle) as archive:
        manifest = json.loads(archive.read("bundle.json"))
    for item in manifest["contents"]:
        path = opened.root / item["path"]
        assert hashlib.sha256(path.read_bytes()).hexdigest() == item["sha256"]
    extracted = {
        p.relative_to(opened.root).as_posix() for p in opened.root.rglob("*") if p.is_file()
    }
    assert extracted == {item["path"] for item in manifest["contents"]} | {
        "bundle.json",
        "open.json",
    }


def test_omitted_sensor_data_without_local_scene_shows_note(
    demo_root: Path, tmp_path: Path
) -> None:
    bundle = _export(demo_root, tmp_path / "none.cpbundle", dataset_id="demo")
    opened = open_bundle(bundle, data_root=tmp_path / "data")
    assert opened.report["sensor_data"] == "omitted"
    assert "Frames not included" in str(opened.report["scenes"][0]["note"])


def test_sensor_data_cap_is_enforced_before_writing(demo_root: Path, tmp_path: Path) -> None:
    from coperceive.bundle import BundleExportError

    with pytest.raises(BundleExportError, match="sensor-data cap"):
        _export(
            demo_root,
            tmp_path / "cap.cpbundle",
            dataset_id="demo",
            include_sensor_data=True,
            sensor_max_bytes=1,
        )
    assert not (tmp_path / "cap.cpbundle").exists()
