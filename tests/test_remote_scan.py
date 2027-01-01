# SPDX-License-Identifier: Apache-2.0
"""``coperceive remote scan``: metadata-only folder and scene discovery."""

from __future__ import annotations

import errno
import json
import os
import sys
from collections.abc import Callable, Collection
from pathlib import Path

import pytest
from coperceive.cli import main
from coperceive.remote import commands as remote_commands
from coperceive.remote import scan as scan_module
from coperceive.remote.scan import ScanError, ScanResult, scan_tree


def _scene(folder: Path, scene_id: str | None = None) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    payload = {"scene_id": scene_id} if scene_id is not None else {}
    (folder / "manifest.json").write_text(json.dumps(payload), encoding="utf-8")
    (folder / "COMPLETE.json").write_text("{}", encoding="utf-8")
    return folder


def _paths(result: ScanResult) -> list[str]:
    return [item["path"] for item in result["folders"]]


def _scan(
    root: Path,
    path: str | Path = ".",
    *,
    depth: int = 2,
    timeout_s: float = 10.0,
    max_entries: int = 200,
    max_total: int = 2000,
    clock: Callable[[], float] | None = None,
) -> ScanResult:
    kwargs: dict[str, object] = {
        "depth": depth,
        "timeout_s": timeout_s,
        "max_entries": max_entries,
        "max_total": max_total,
    }
    if clock is not None:
        kwargs["clock"] = clock
    return scan_tree(root, path, **kwargs)  # pyright: ignore[reportArgumentType]


def test_scan_finds_nested_scenes_and_datasets(tmp_path: Path) -> None:
    root = tmp_path / "data"
    _scene(root / "dataset_a" / "scene_one", "one")
    _scene(root / "dataset_a" / "scene_two", "two")
    _scene(root / "deep" / "level1" / "scene_three", "three")
    (root / "plain").mkdir(parents=True)

    shallow = _scan(root, depth=2)
    assert shallow["status"] == "ok"
    assert shallow["truncated"] is False
    shallow_paths = _paths(shallow)
    assert "." in shallow_paths
    assert "dataset_a" in shallow_paths
    assert "dataset_a/scene_one" in shallow_paths
    assert "deep" in shallow_paths
    assert "deep/level1" in shallow_paths
    assert "deep/level1/scene_three" not in shallow_paths  # beyond depth 2
    scenes = shallow["scenes"]
    assert isinstance(scenes, list)
    assert {item["path"] for item in scenes} == {"dataset_a/scene_one", "dataset_a/scene_two"}
    assert {item["scene_id"] for item in scenes} == {"one", "two"}

    datasets = shallow["datasets"]
    assert isinstance(datasets, list)
    by_path = {item["path"]: item["scene_count"] for item in datasets}
    assert by_path == {"dataset_a": 2, ".": 2}

    deeper = _scan(root, depth=3)
    assert deeper["scene_count"] == 3
    scenes = deeper["scenes"]
    assert isinstance(scenes, list)
    assert {item["scene_id"] for item in scenes} == {"one", "two", "three"}
    datasets = deeper["datasets"]
    assert isinstance(datasets, list)
    by_path = {item["path"]: item["scene_count"] for item in datasets}
    assert by_path == {"dataset_a": 2, "deep": 1, "deep/level1": 1, ".": 3}


def test_scan_marks_a_scene_root(tmp_path: Path) -> None:
    root = tmp_path / "data"
    scene = _scene(root / "synth_001", "synth_001")
    result = _scan(root, path=scene, depth=1)
    assert result["relative_path"] == "synth_001"
    assert result["scenes"] == [
        {"path": "synth_001", "scene_id": "synth_001", "folder_name": "synth_001"}
    ]
    folders = result["folders"]
    assert isinstance(folders, list)
    assert folders[0]["is_scene"] is True
    assert folders[0]["has_manifest"] is True
    assert folders[0]["has_complete"] is True


@pytest.mark.parametrize("shallow", [False, True])
def test_an_old_scene_set_aside_by_a_preparation_is_not_a_scene(
    tmp_path: Path, shallow: bool
) -> None:
    root = tmp_path / "data"
    _scene(root / "s1", "s1")
    _scene(root / ".old-s1", "s1")

    result = scan_tree(root, ".", shallow=shallow)

    assert [scene["path"] for scene in result["scenes"]] == ["s1"]
    folders = {folder["path"]: folder for folder in result["folders"]}
    assert folders["."]["scene_count"] == 1
    assert folders[".old-s1"]["is_scene"] is False  # the folder itself is still listed


def test_scan_falls_back_to_the_folder_name_for_a_bad_manifest(tmp_path: Path) -> None:
    root = tmp_path / "data"
    folder = root / "broken"
    folder.mkdir(parents=True)
    (folder / "manifest.json").write_text("not json", encoding="utf-8")
    (folder / "COMPLETE.json").write_text("{}", encoding="utf-8")
    result = _scan(root, depth=1)
    scenes = result["scenes"]
    assert isinstance(scenes, list)
    assert scenes[0]["path"] == "broken"
    assert scenes[0]["scene_id"] == "broken"


def test_scan_refuses_a_path_outside_the_root(tmp_path: Path) -> None:
    root = tmp_path / "data"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()

    with pytest.raises(ScanError, match="outside the data root"):
        scan_tree(root, outside)
    with pytest.raises(ScanError, match="must not contain '\\.\\.'"):
        scan_tree(root, root / ".." / "outside")
    with pytest.raises(ScanError, match="must not contain '\\.\\.'"):
        scan_tree(root, "../outside")


def test_scan_follows_a_readable_symlink_directory_outside_the_root(tmp_path: Path) -> None:
    root = tmp_path / "data"
    root.mkdir()
    outside = tmp_path / "outside"
    _scene(outside / "hidden_scene", "hidden")
    (root / "escape").symlink_to(outside, target_is_directory=True)
    (root / "inside").mkdir()

    result = _scan(root, depth=2)
    assert result["status"] == "ok"
    assert result["truncated"] is False
    assert "escape" in _paths(result)
    assert result["scene_count"] == 1
    assert result["scenes"][0]["path"].startswith("escape/")


def test_scan_still_refuses_an_absolute_path_outside_the_root(tmp_path: Path) -> None:
    root = tmp_path / "data"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "escape").symlink_to(outside, target_is_directory=True)

    with pytest.raises(ScanError, match="outside the data root"):
        scan_tree(root, outside)


def test_a_listed_symlink_folder_can_be_opened_and_keeps_its_alias(tmp_path: Path) -> None:
    root = tmp_path / "data"
    root.mkdir()
    outside = tmp_path / "shared"
    (outside / "child" / "leaf").mkdir(parents=True)
    (root / "griffin").symlink_to(outside, target_is_directory=True)

    listing = _scan(root, depth=2)
    assert "griffin" in _paths(listing)
    assert "griffin/child" in _paths(listing)
    opened = scan_tree(root, "griffin")
    assert opened["relative_path"] == "griffin"
    assert "griffin/child" in {folder["path"] for folder in opened["folders"]}


def test_scan_follows_a_symlink_that_stays_inside_the_root(tmp_path: Path) -> None:
    root = tmp_path / "data"
    _scene(root / "real" / "scene_one", "one")
    (root / "alias").symlink_to(root / "real", target_is_directory=True)
    result = _scan(root, depth=2)
    scenes = result["scenes"]
    assert isinstance(scenes, list)
    scene_paths = {item["path"] for item in scenes}
    # The alias is a second name for the same folder; it must not be scanned twice.
    assert scene_paths <= {"real/scene_one", "alias/scene_one"}
    assert len(scene_paths) == 1


def test_scan_depth_bound_is_not_truncation(tmp_path: Path) -> None:
    root = tmp_path / "data"
    _scene(root / "a" / "b" / "scene", "s")
    level_zero = _scan(root, depth=0)
    assert _paths(level_zero) == ["."]
    assert level_zero["truncated"] is False
    level_one = _scan(root, depth=1)
    assert _paths(level_one) == [".", "a"]
    level_two = _scan(root, depth=2)
    assert "a/b" in _paths(level_two)
    assert "a/b/scene" not in _paths(level_two)


def test_scan_entry_limit_truncates(tmp_path: Path) -> None:
    root = tmp_path / "data"
    for index in range(6):
        (root / f"dir_{index}").mkdir(parents=True)
    result = _scan(root, depth=1, max_entries=3)
    assert result["status"] == "ok"
    assert result["truncated"] is True
    assert result["truncated_reason"] == "entry limit"
    # The path itself plus at most max_entries children were described.
    assert result["folder_count"] <= 1 + 3


def test_scan_total_limit_truncates(tmp_path: Path) -> None:
    root = tmp_path / "data"
    (root / "a" / "b" / "c" / "d").mkdir(parents=True)
    result = _scan(root, depth=4, max_total=2)
    assert result["truncated"] is True
    assert result["truncated_reason"] == "total limit"
    assert result["folder_count"] <= 2


def test_scan_timeout_returns_partial_results(tmp_path: Path) -> None:
    root = tmp_path / "data"
    for index in range(8):
        (root / f"level_{index}").mkdir(parents=True)
        for child in range(4):
            (root / f"level_{index}" / f"child_{child}").mkdir()

    class Clock:
        ticks = 0

        def __call__(self) -> float:
            self.ticks += 1
            return self.ticks * 0.4

    result = _scan(root, depth=2, timeout_s=1.0, clock=Clock())
    assert result["status"] == "ok"
    assert result["truncated"] is True
    assert result["truncated_reason"] == "timeout"
    assert result["folder_count"] >= 1


def test_scan_never_opens_data_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("permissions are not enforced for root")
    root = tmp_path / "data"
    scene = _scene(root / "scene_one", "one")
    points = scene / "points.bin"
    points.write_bytes(b"data that must not be read")
    points.chmod(0o000)
    try:
        result = _scan(root, depth=2)
    finally:
        points.chmod(0o644)
    assert result["scene_count"] == 1
    assert result["scenes"][0]["scene_id"] == "one"


def test_scan_handles_spaces_quotes_and_shell_metacharacters(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "data dir"
    _scene(root / "a b" / "scene one", "one")
    _scene(root / 'quo"te' / "scene two", "two")
    weird = "a; touch pwned"
    _scene(root / weird / "scene three", "three")

    result = _scan(root, depth=2)
    paths = _paths(result)
    assert "a b/scene one" in paths
    assert 'quo"te/scene two' in paths
    assert f"{weird}/scene three" in paths
    json.dumps(result)  # the whole description stays JSON-serialisable

    # A --path that looks like a shell command is treated as a plain path: no
    # shell is involved, so the "touch" never runs and the path is just missing.
    with pytest.raises(SystemExit) as caught:
        main(
            ["remote", "scan", "--root", str(root), "--path", "x; touch /tmp/coperceive-scan-pwned"]
        )
    assert caught.value.code == 1
    error = json.loads(capsys.readouterr().out)
    assert error["status"] == "error"
    assert "must not contain" not in error["error"]
    assert not Path("/tmp/coperceive-scan-pwned").exists()


def test_scan_cli_prints_json_and_uses_exit_codes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "data"
    _scene(root / "scene_one", "one")

    main(["remote", "scan", "--root", str(root), "--path", ".", "--depth", "1"])
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["status"] == "ok"
    assert payload["scenes"] == [
        {"path": "scene_one", "scene_id": "one", "folder_name": "scene_one"}
    ]

    with pytest.raises(SystemExit) as caught:
        main(["remote", "scan", "--root", str(root), "--path", "../outside"])
    assert caught.value.code == 1
    error = json.loads(capsys.readouterr().out)
    assert error["status"] == "error"
    assert "must not contain '..'" in error["error"]


def test_scan_rejects_out_of_range_bounds(tmp_path: Path) -> None:
    root = tmp_path / "data"
    root.mkdir()
    with pytest.raises(ScanError, match="depth must be between 0 and 4"):
        scan_tree(root, ".", depth=5)
    with pytest.raises(ScanError, match="timeout must be more than 0"):
        scan_tree(root, ".", timeout_s=0)
    with pytest.raises(ScanError, match="timeout must be more than 0"):
        scan_tree(root, ".", timeout_s=31)
    with pytest.raises(ScanError, match="max-entries must be between 1 and 1000"):
        scan_tree(root, ".", max_entries=0)
    with pytest.raises(ScanError, match="max-total must be between 1 and 10000"):
        scan_tree(root, ".", max_total=0)


def _opencood(root: Path, splits: tuple[str, ...], agents: tuple[str, ...]) -> None:
    for split in splits:
        for agent in agents:
            (root / split / "2021_08_18_19_11_02" / agent).mkdir(parents=True)


def test_scan_recognises_the_folders_it_lists(tmp_path: Path) -> None:
    """'Recognised as' in the Servers browser: only what the listings say."""
    root = tmp_path / "data"
    _opencood(root / "opv2v", ("train", "test"), ("641", "650"))
    _opencood(root / "v2xset", ("train",), ("-1", "641"))
    for side in ("vehicle-side", "drone-side"):
        (root / "griffin" / side).mkdir(parents=True)
        (root / "griffin" / side / "scene_infos.json").write_text("{}", encoding="utf-8")
    (root / "ckpts").mkdir()
    for name in ("net_epoch30.pth", "net_epoch40.pth", "config.yaml"):
        (root / "ckpts" / name).write_text("x", encoding="utf-8")
    _opencood(root / "opencood" / "a", ("train",), ("641",))
    _opencood(root / "opencood" / "b", ("test",), ("-1",))
    _scene(root / "prepared" / "scene_one", "one")
    (root / "plain" / "child").mkdir(parents=True)

    labels = {
        folder["path"]: folder["recognised"]
        for folder in _scan(root, depth=2)["folders"]
        if folder["depth"] == 1
    }
    assert labels == {
        "opv2v": "OPV2V · train, test",
        "v2xset": "V2XSet · train",
        "griffin": "Griffin",
        "ckpts": "Checkpoints · 2",
        "opencood": "OpenCOOD root · 2 datasets",
        "prepared": "Schema 1 scenes · 1",
        "plain": None,
    }
    split = scan_tree(root, "opv2v", depth=1)
    assert {f["path"]: f["recognised"] for f in split["folders"] if f["depth"] == 1} == {
        "opv2v/test": "OPV2V · test split",
        "opv2v/train": "OPV2V · train split",
    }


def test_scan_stops_recognising_at_the_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "data"
    for name in ("a", "b"):
        _opencood(root / name, ("train",), ("641",))
    now = [0.0]
    real = scan_module.recognise

    def slow(folder: Path) -> str | None:
        now[0] = 99.0  # the first label uses up the time budget
        return real(folder)

    monkeypatch.setattr(scan_module, "recognise", slow)
    result = _scan(root, depth=1, timeout_s=5.0, clock=lambda: now[0])
    labels = [folder["recognised"] for folder in result["folders"] if folder["depth"] == 1]
    assert labels == ["OPV2V · train", None]
    assert result["truncated"] is True and result["truncated_reason"] == "timeout"


def _shallow_tree(root: Path) -> Path:
    target = root / "ds"
    _scene(target / "s1", "one")
    _scene(target / "s2", "two")
    (target / "plain" / "deeper").mkdir(parents=True)
    (target / "half").mkdir()
    (target / "half" / "manifest.json").write_text("{}", encoding="utf-8")
    (target / "readme.txt").write_text("x", encoding="utf-8")
    return target


def test_shallow_scan_lists_one_level_and_leaves_child_counts_unknown(tmp_path: Path) -> None:
    root = tmp_path / "data"
    _shallow_tree(root)

    result = scan_tree(root, "ds", shallow=True)

    assert result["status"] == "ok" and result["truncated"] is False
    assert result["depth"] == 1
    folders = {folder["path"]: folder for folder in result["folders"]}
    assert list(folders) == ["ds", "ds/half", "ds/plain", "ds/s1", "ds/s2"]
    target = folders["ds"]
    assert (target["depth"], target["subfolder_count"], target["file_count"]) == (0, 4, 1)
    assert target.get("counted") is True
    assert (target["dataset"], target["scene_count"]) == (True, 2)
    assert target["recognised"] == "Schema 1 scenes · 2"
    for name in ("half", "plain", "s1", "s2"):
        child = folders[f"ds/{name}"]
        assert child.get("counted") is False
        assert (child["depth"], child["subfolder_count"], child["file_count"]) == (1, 0, 0)
    assert (folders["ds/s1"]["is_scene"], folders["ds/s1"]["recognised"]) == (True, "Scene")
    # Existence checks only: a scene child's manifest is not read for its id.
    assert folders["ds/s1"]["scene_id"] is None
    half = folders["ds/half"]
    assert (half["is_scene"], half["has_manifest"], half["has_complete"]) == (False, True, False)
    assert folders["ds/plain"]["recognised"] is None
    assert result["scenes"] == [
        {"path": "ds/s1", "scene_id": "s1", "folder_name": "s1"},
        {"path": "ds/s2", "scene_id": "s2", "folder_name": "s2"},
    ]


def test_shallow_scan_reads_only_the_target_and_recognises_only_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "data"
    target = root / "ds"
    for name in ("a", "b"):
        _opencood(target / name, ("train",), ("641",))
    (target / "plain" / "child").mkdir(parents=True)
    (target / "net_epoch30.pth").write_text("x", encoding="utf-8")
    listed: list[str] = []
    real_scandir = os.scandir

    def scandir(path: str | Path) -> object:
        listed.append(str(path))
        return real_scandir(path)

    # The real recognise, watched: the target label must not list or probe the
    # children (a full scan would call this folder "OpenCOOD root · 2 datasets").
    recognised: list[Path] = []
    real_recognise = scan_module.recognise

    def recognise(folder: Path, *, file_names: Collection[str] | None = None) -> str | None:
        recognised.append(folder)
        return real_recognise(folder, file_names=file_names)

    monkeypatch.setattr(scan_module.os, "scandir", scandir)
    monkeypatch.setattr(scan_module, "recognise", recognise)
    result = scan_tree(root, "ds", shallow=True)

    assert listed == [str(target.resolve())]
    assert recognised == [target.resolve()]
    labels = {folder["path"]: folder["recognised"] for folder in result["folders"]}
    assert labels == {"ds": "Checkpoints · 1", "ds/a": None, "ds/b": None, "ds/plain": None}


def test_a_shallow_scan_still_labels_a_dataset_target_from_its_own_splits(
    tmp_path: Path,
) -> None:
    root = tmp_path / "data"
    _opencood(root / "opv2v", ("train", "test"), ("641", "650"))

    assert scan_tree(root, "opv2v", shallow=True)["folders"][0]["recognised"] == (
        "OPV2V · train, test"
    )
    assert scan_tree(root, "opv2v/train", shallow=True)["folders"][0]["recognised"] == (
        "OPV2V · train split"
    )


def test_an_entry_limited_shallow_scan_still_lists_what_it_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "data"
    for name in ("a", "b", "c", "d"):
        (root / "big" / name).mkdir(parents=True)
    recognised: list[Path] = []

    def recognise(folder: Path, *, file_names: Collection[str] | None = None) -> str | None:
        recognised.append(folder)
        return "Recognised target"

    monkeypatch.setattr(scan_module, "recognise", recognise)
    result = scan_tree(root, "big", shallow=True, max_entries=2)

    assert result["truncated"] is True and result["truncated_reason"] == "entry limit"
    children = [folder for folder in result["folders"] if folder["depth"] == 1]
    assert len(children) == 2 and all(child.get("counted") is False for child in children)
    assert recognised == [(root / "big").resolve()]


def test_shallow_scan_stops_at_the_deadline(tmp_path: Path) -> None:
    root = tmp_path / "data"
    _shallow_tree(root)
    now = [0.0]

    def clock() -> float:
        now[0] += 1.0  # every reading takes a second
        return now[0]

    result = scan_tree(root, "ds", shallow=True, timeout_s=3.0, clock=clock)
    assert result["truncated"] is True and result["truncated_reason"] == "timeout"
    assert len(result["folders"]) < 5


def test_a_shallow_scan_past_the_deadline_keeps_the_child_names_it_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "data"
    _shallow_tree(root)
    now = [0.0]
    real_read_entries = scan_module._read_entries  # pyright: ignore[reportPrivateUsage]

    def read_entries(*args: object) -> tuple[list[str], list[tuple[str, Path]]]:
        found = real_read_entries(*args)  # pyright: ignore[reportArgumentType]
        now[0] = 99.0  # the listing itself used up the time budget
        return found

    monkeypatch.setattr(scan_module, "_read_entries", read_entries)
    result = scan_tree(root, "ds", shallow=True, timeout_s=3.0, clock=lambda: now[0])

    assert result["status"] == "ok"
    assert result["truncated"] is True and result["truncated_reason"] == "timeout"
    # Every child the listing read is shown; only the two checks were left out.
    folders = {folder["path"]: folder for folder in result["folders"]}
    assert list(folders) == ["ds", "ds/half", "ds/plain", "ds/s1", "ds/s2"]
    for name in ("half", "plain", "s1", "s2"):
        child = folders[f"ds/{name}"]
        assert (child["has_manifest"], child["has_complete"], child["is_scene"]) == (
            False,
            False,
            False,
        )
        assert child.get("counted") is False and child["recognised"] is None
    assert result["scenes"] == []
    assert folders["ds"]["recognised"] is None  # no time left to label the target


def test_a_full_scan_document_has_no_counted_field(tmp_path: Path) -> None:
    root = tmp_path / "data"
    _shallow_tree(root)
    assert all("counted" not in folder for folder in _scan(root)["folders"])


def _is_dir_raising(monkeypatch: pytest.MonkeyPatch, names: set[str]) -> None:
    """Path.is_dir raises EACCES for these names, as it does below a folder this
    account cannot enter (os.path.isdir would say False instead)."""
    real_is_dir = Path.is_dir

    def is_dir(self: Path, **kwargs: bool) -> bool:
        if self.name in names:
            raise PermissionError(errno.EACCES, "Permission denied", str(self))
        return real_is_dir(self, **kwargs)

    monkeypatch.setattr(Path, "is_dir", is_dir)


def test_a_path_that_cannot_be_checked_is_a_scan_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "data"
    (root / "locked" / "sub").mkdir(parents=True)
    _is_dir_raising(monkeypatch, {"sub"})
    denied = r"\(Permission denied\)"
    with pytest.raises(ScanError, match=rf"the path cannot be read: locked/sub {denied}"):
        scan_tree(root, "locked/sub", shallow=True)
    _is_dir_raising(monkeypatch, {"data"})
    with pytest.raises(ScanError, match=rf"the data root cannot be read: .*{denied}"):
        scan_tree(root, ".", shallow=True)


def test_a_typed_path_below_a_folder_that_cannot_be_entered_is_a_scan_error(
    tmp_path: Path,
) -> None:
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("permissions are not enforced for root")
    root = tmp_path / "data"
    (root / "locked" / "sub").mkdir(parents=True)
    (root / "locked").chmod(0o000)
    try:
        with pytest.raises(ScanError, match="locked/sub"):
            scan_tree(root, "locked/sub", shallow=True)
    finally:
        (root / "locked").chmod(0o755)


def test_a_symlink_whose_target_cannot_be_checked_is_skipped_not_the_listing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "data"
    (root / "good").mkdir(parents=True)
    (tmp_path / "locked" / "hidden").mkdir(parents=True)
    (root / "link").symlink_to(tmp_path / "locked" / "hidden", target_is_directory=True)
    _is_dir_raising(monkeypatch, {"hidden"})
    for shallow in (True, False):
        result = scan_tree(root, ".", shallow=shallow, depth=1)
        assert result["status"] == "ok"
        assert _paths(result) == [".", "good"]
        assert result["skipped"] == [
            {"path": "link", "reason": "symlink target cannot be read: Permission denied"}
        ]


def test_a_name_that_is_not_utf8_is_skipped_and_the_rest_listed(tmp_path: Path) -> None:
    if sys.getfilesystemencoding().lower().replace("-", "") != "utf8":
        pytest.skip("names decode without surrogates under a non-UTF-8 file system encoding")
    root = tmp_path / "data"
    (root / "good").mkdir(parents=True)
    try:
        os.mkdir(os.fsencode(root) + b"/bad\x82")
    except OSError:
        pytest.skip("this file system refuses names that are not UTF-8")
    for shallow in (True, False):
        result = scan_tree(root, ".", shallow=shallow, depth=1)
        # No lone surrogate anywhere: the app's JSON reader would refuse the document.
        json.dumps(result, ensure_ascii=False).encode("utf-8")
        assert _paths(result) == [".", "good"]
        assert result["skipped"] == [{"path": "bad\ufffd", "reason": "name is not valid UTF-8"}]


def test_scan_cli_prints_a_result_line_for_any_os_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def failing_scan(**_kwargs: object) -> ScanResult:
        raise PermissionError(errno.EACCES, "Permission denied")

    monkeypatch.setattr(remote_commands, "scan_tree", failing_scan)
    argv = ["remote", "scan", "--root", str(tmp_path), "--path", "ds", "--shallow"]
    expected = {"status": "error", "error": "could not read ds: Permission denied"}

    with pytest.raises(SystemExit) as caught:
        main([*argv, "--progress-json"])
    assert caught.value.code == 1
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [event["event"] for event in events] == ["started", "result"]
    assert events[1]["document"] == expected

    with pytest.raises(SystemExit) as caught:
        main(argv)
    assert caught.value.code == 1
    assert json.loads(capsys.readouterr().out) == expected


def test_scan_cli_progress_json_lists_then_returns_one_result_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "data"
    target = _shallow_tree(root)

    main(["remote", "scan", "--root", str(root), "--path", "ds", "--shallow", "--progress-json"])
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [event["event"] for event in events] == ["started", "listing", "result"]
    assert {event["schema"] for event in events} == {"coperceive-progress-1"}
    assert events[1]["path"] == str(target.resolve())
    document = events[2]["document"]
    assert document["status"] == "ok" and document["depth"] == 1
    assert document["folder_count"] == 5

    with pytest.raises(SystemExit) as caught:
        main(["remote", "scan", "--root", str(root), "--path", "../outside", "--progress-json"])
    assert caught.value.code == 1
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [event["event"] for event in events] == ["started", "result"]
    assert events[1]["document"]["status"] == "error"
    assert "must not contain '..'" in events[1]["document"]["error"]
