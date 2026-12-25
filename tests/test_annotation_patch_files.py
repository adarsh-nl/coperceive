# SPDX-License-Identifier: Apache-2.0
"""Patch files on disk: where a patch is kept, ``patches new`` and ``patches apply --out``."""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
from coperceive import cli
from coperceive.model import SCHEMA_VERSION, Scene
from coperceive.patches import files
from coperceive.patches.apply import PatchedScene, apply_patch
from coperceive.patches.files import (
    COPY_GENERATOR,
    create_patch,
    patch_location,
    write_patched_copy,
)
from coperceive.patches.format import (
    PATCHES_DIR,
    Patch,
    PatchError,
    annotations_fingerprint,
    load_patch,
    new_patch,
    read_document,
)
from coperceive.store import read_scene, write_scene
from coperceive.viewdata import scene_directories

from tests.cooperative import cooperative_scene

# Spaces, quotes, $, backticks and a letter outside ASCII (one that Latin-1 can also
# encode, so the test does not depend on the file-name encoding of the machine).
SHELLY = " 'q' \"d\" $HOME `x` \u00fc"


def _prepared(scenes: Path, scene: Scene | None = None) -> tuple[Scene, Path]:
    scene = cooperative_scene() if scene is None else scene
    folder = scenes / scene.scene_id
    write_scene(scene, folder)
    marker = {"scene_id": scene.scene_id, "schema_version": SCHEMA_VERSION, "adapter": "fixture"}
    (folder / "COMPLETE.json").write_text(json.dumps(marker), encoding="utf-8")
    return scene, folder


def _hashes(folder: Path) -> dict[str, str]:
    return {
        path.relative_to(folder).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


def _run(capsys: pytest.CaptureFixture[str], *argv: object) -> tuple[int, str, str]:
    code = 0
    try:
        cli.main(["patches", *(str(item) for item in argv)])
    except SystemExit as stop:
        code = stop.code if isinstance(stop.code, int) else 1
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _edit(entry_id: str, op: str, agent_id: str, time_us: int, **fields: object) -> dict[str, Any]:
    entry = {"id": entry_id, "entry": "edit", "op": op, "agent_id": agent_id, "time_us": time_us}
    return {**entry, **fields}


def _edits() -> list[dict[str, Any]]:
    """Move the vehicle's track 42, delete the uav's track 5 and add a cone."""
    key = {"track_id": "42"}
    cone = {"center": [3.0, 4.0, 0.0], "rotation": [1.0, 0.0, 0.0, 0.0], "size_lwh": [0.3] * 3}
    add = _edit("a1", "add", "vehicle", 100_000, frame="world", track_id=None, category="cone")
    return [
        _edit("m1", "set_center", "vehicle", 100_000, box=key, frame="body", center=[1, 0, 0]),
        _edit("d1", "delete", "uav", 100_000, box={"track_id": "5"}),
        {**add, **cone},
    ]


def _write_patch(path: Path, scene: Scene, log: list[dict[str, Any]]) -> None:
    document = cast(dict[str, Any], new_patch(scene, "review-1"))
    document["log"] = log
    path.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")


# --- where a patch is kept, and starting one ------------------------------------------


def test_a_new_patch_is_created_beside_the_scenes_and_never_overwritten(tmp_path: Path) -> None:
    scenes = tmp_path / "scenes"
    scene, folder = _prepared(scenes)
    before = _hashes(folder)
    expected = scenes / PATCHES_DIR / "coop-fixture" / "review-1.json"
    assert patch_location(scenes, "coop-fixture", "review-1") == expected
    assert not expected.parent.exists()  # finding the place creates nothing

    path = create_patch(scenes, scene, "review-1")
    assert path == expected
    assert read_document(path) == new_patch(scene, "review-1")
    assert load_patch(read_document(path)).edits == ()

    path.write_text('{"kept": true}', encoding="utf-8")  # someone's work in that file
    with pytest.raises(PatchError) as caught:
        create_patch(scenes, scene, "review-1")
    message = str(caught.value)
    assert message.startswith(f"patch review-1 of scene 'coop-fixture' already exists: {path}.")
    assert "never overwritten: choose another patch id" in message
    assert path.read_text(encoding="utf-8") == '{"kept": true}'
    assert create_patch(scenes, scene, "review-2").name == "review-2.json"
    assert _hashes(folder) == before
    assert scene_directories(scenes) == [folder]  # the patches folder is not a scene


@pytest.mark.parametrize(
    ("scene_id", "patch_id", "expected"),
    [
        ("coop-fixture", "../up", "'../up' cannot be a patch id: it must be 1 to 64 letters"),
        ("coop-fixture", "-dash", "'-dash' cannot be a patch id: it must be 1 to 64"),
        ("coop-fixture", "a" * 65, "cannot be a patch id: it must be 1 to 64"),
        ("coop-fixture", "x.example.org", "cannot be a patch id: it looks like a host name"),
        ("..", "review-1", "scene id '..' cannot be named in a patch: it must be one folder"),
        ("a/b", "review-1", "scene id 'a/b' cannot be named in a patch: it must be one folder"),
        ("cam@site", "review-1", "it looks like an account or e-mail address"),
        ("", "review-1", "scene id '' cannot be named in a patch: it must be a non-empty"),
    ],
)
def test_an_id_the_checker_refuses_is_refused_before_anything_is_created(
    tmp_path: Path, scene_id: str, patch_id: str, expected: str
) -> None:
    with pytest.raises(PatchError) as caught:
        patch_location(tmp_path / "scenes", scene_id, patch_id)
    assert expected in str(caught.value)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("patch_id", ["CON", "nul.x", "aux", "Com1"])
def test_a_patch_id_that_windows_reserves_is_refused(tmp_path: Path, patch_id: str) -> None:
    with pytest.raises(PatchError) as caught:
        patch_location(tmp_path / "scenes", "coop-fixture", patch_id)
    assert str(caught.value) == (
        f"{patch_id!r} cannot be a patch id: it names a device on Windows, where no file can be "
        f"called {patch_id}.json. Choose another id."
    )


@pytest.mark.parametrize("scene_id", ["Annotation-Patches", "ANNOTATION-PATCHES"])
def test_a_scene_named_like_the_patches_folder_in_other_letter_case_is_refused(
    tmp_path: Path, scene_id: str
) -> None:
    scenes = tmp_path / "scenes"
    with pytest.raises(PatchError) as caught:
        patch_location(scenes, scene_id, "review-1")
    assert str(caught.value) == (
        f"scene {scene_id!r} has the name of the folder that holds the patches of every scene "
        f"in {scenes} (letter case aside, which many file systems ignore), so its patches would "
        "lie inside its own folder: keep the patches in a folder of your own (`--patches DIR` "
        "on the command line)."
    )
    mine = tmp_path / "mine"
    assert patch_location(scenes, scene_id, "review-1", patches=mine) == (
        mine / scene_id / "review-1.json"
    )


def test_a_scene_named_like_the_patches_folder_keeps_its_patches_elsewhere(tmp_path: Path) -> None:
    scenes = tmp_path / "scenes"
    scene, _folder = _prepared(scenes, replace(cooperative_scene(), scene_id=PATCHES_DIR))
    with pytest.raises(PatchError) as caught:
        create_patch(scenes, scene, "review-1")
    assert str(caught.value) == (
        f"scene 'annotation-patches' has the name of the folder that holds the patches of "
        f"every scene in {scenes}, so its patches would lie inside its own folder: keep the "
        "patches in a folder of your own (`--patches DIR` on the command line)."
    )
    elsewhere = tmp_path / "patches"
    path = create_patch(scenes, scene, "review-1", patches=elsewhere)
    assert path == elsewhere / PATCHES_DIR / "review-1.json"


def test_a_link_in_place_of_the_patches_folder_or_of_the_scenes_folder_in_it_is_refused(
    tmp_path: Path,
) -> None:
    scenes = tmp_path / "scenes"
    scene, _folder = _prepared(scenes)
    target = tmp_path / "target"
    target.mkdir()
    (scenes / PATCHES_DIR).symlink_to(target, target_is_directory=True)
    with pytest.raises(PatchError) as caught:
        create_patch(scenes, scene, "review-1")
    assert str(caught.value).startswith(f"{scenes / PATCHES_DIR} is a link. Patches are kept")
    assert "replace the link with a folder, or keep the patches in a folder" in str(caught.value)

    (scenes / PATCHES_DIR).unlink()
    (scenes / PATCHES_DIR).mkdir()
    (scenes / PATCHES_DIR / "coop-fixture").symlink_to(target, target_is_directory=True)
    with pytest.raises(PatchError) as caught:
        create_patch(scenes, scene, "review-1")
    assert str(caught.value).startswith("unsafe scene path: 'coop-fixture' is a symlink. The")

    mine = tmp_path / "mine"
    (mine / "coop-fixture").parent.mkdir()
    (mine / "coop-fixture").symlink_to(target, target_is_directory=True)
    with pytest.raises(PatchError, match="is a symlink"):
        create_patch(scenes, scene, "review-1", patches=mine)
    assert list(target.iterdir()) == []

    # A folder named with --patches is the user's choice, and may itself be a link.
    named = tmp_path / "named"
    named.symlink_to(target, target_is_directory=True)
    create_patch(scenes, scene, "review-1", patches=named)
    assert [path.name for path in (target / "coop-fixture").iterdir()] == ["review-1.json"]


def test_patches_inside_the_scenes_own_folder_are_refused(tmp_path: Path) -> None:
    scenes = tmp_path / "scenes"
    scene, folder = _prepared(scenes)
    before = _hashes(folder)
    link = tmp_path / "link"
    link.symlink_to(folder, target_is_directory=True)
    for patches in (scenes, folder, folder / "notes", link):
        with pytest.raises(PatchError) as caught:
            create_patch(scenes, scene, "review-1", patches=patches)
        message = str(caught.value)
        assert message.startswith(f"{patches / 'coop-fixture'} is the folder of scene")
        assert (
            "'coop-fixture', inside it or reached through it, and preparing the scene again "
            "can delete that folder with its patches: keep the patches in a folder of your own"
        ) in message
    assert _hashes(folder) == before
    assert sorted(path.name for path in folder.iterdir()) == sorted(before)


def test_a_patches_folder_that_cannot_be_created_points_to_the_override(tmp_path: Path) -> None:
    scenes = tmp_path / "scenes"
    scene, _folder = _prepared(scenes)
    (scenes / PATCHES_DIR).write_text("not a folder", encoding="utf-8")
    with pytest.raises(PatchError) as caught:
        create_patch(scenes, scene, "review-1")
    message = str(caught.value)
    assert message.startswith(f"cannot create the folder {scenes / PATCHES_DIR / 'coop-fixture'}")
    assert message.endswith(
        "Where the scenes folder is read-only or is a cache of a cluster's scenes, keep the "
        "patches in a folder of your own (`--patches DIR` on the command line)."
    )
    assert create_patch(scenes, scene, "review-1", patches=tmp_path / "mine").is_file()


# --- patches new ---------------------------------------------------------------------


def test_the_command_line_starts_a_patch_that_check_accepts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    scenes = tmp_path / "scenes"
    _scene, folder = _prepared(scenes)
    before = _hashes(folder)
    path = scenes / PATCHES_DIR / "coop-fixture" / "review-1.json"

    code, out, err = _run(capsys, "new", "coop-fixture", "review-1", "--scenes", scenes)
    assert (code, err) == (0, "")
    assert out.splitlines() == [
        f"wrote {path}: patch review-1 of scene coop-fixture (9 boxes), with an empty log"
    ]
    code, out, err = _run(capsys, "check", path, "--scenes", scenes)
    assert (code, err) == (0, "")
    assert out.splitlines()[-1].startswith("applies: 9 boxes before, 9 after (0 edited")

    code, out, err = _run(capsys, "new", "coop-fixture", "review-1", "--scenes", scenes)
    assert (code, out) == (1, "")
    assert err.startswith(f"patch review-1 of scene 'coop-fixture' already exists: {path}.")
    code, out, err = _run(capsys, "new", "coop-fixture", "../x", "--scenes", scenes)
    assert (code, out) == (1, "") and "'../x' cannot be a patch id" in err
    code, out, err = _run(capsys, "new", "elsewhere", "review-1", "--scenes", scenes)
    assert (code, out) == (1, "") and "has no scene directory named 'elsewhere'" in err

    write_scene(cooperative_scene(), scenes / "renamed")  # its manifest says coop-fixture
    code, out, err = _run(capsys, "new", "renamed", "review-1", "--scenes", scenes)
    assert (code, out) == (1, "")
    assert err.startswith("the scene in directory 'renamed' records the scene id 'coop-fixture'")
    assert not (scenes / PATCHES_DIR / "renamed").exists()
    assert _hashes(folder) == before


def test_the_command_line_takes_paths_and_ids_with_shell_characters(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    scenes = tmp_path / f"-scenes{SHELLY}"
    scene_id = f"-junction{SHELLY}"
    scene, folder = _prepared(scenes, replace(cooperative_scene(), scene_id=scene_id))
    patches = tmp_path / f"-patches{SHELLY}"

    code, out, err = _run(capsys, "new", "--scenes", scenes, "--", scene_id, "review-1")
    assert (code, err) == (0, "")
    path = scenes / PATCHES_DIR / scene_id / "review-1.json"
    assert out.startswith(f"wrote {path}: patch review-1 of scene {scene_id} (9 boxes)")
    code, out, err = _run(
        capsys, "new", "--scenes", scenes, "--patches", patches, "--", scene_id, "review-2"
    )
    assert (code, err) == (0, "")
    assert (patches / scene_id / "review-2.json").is_file()

    _write_patch(path, scene, _edits())
    monkeypatch.chdir(tmp_path)  # relative paths that start with "-"
    out_dir = Path(f"-copy{SHELLY}") / scene_id
    code, out, err = _run(capsys, "apply", path, f"--scenes=-scenes{SHELLY}", f"--out={out_dir}")
    assert (code, err) == (0, "")
    assert out.splitlines()[0] == (
        f"wrote a patched copy of scene {scene_id} to {out_dir}: 9 boxes (1 edited, 1 added, "
        "1 deleted), 0 keyframes; the scene is unchanged"
    )
    expected = apply_patch(scene, load_patch(read_document(path))).scene.annotations
    assert read_scene(tmp_path / out_dir).annotations == expected
    assert read_scene(folder).annotations == scene.annotations


# --- patches apply --out ---------------------------------------------------------------


def test_a_patched_copy_reads_back_patched_and_the_scene_is_unchanged(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    scenes = tmp_path / "scenes"
    scene, folder = _prepared(scenes)
    path = tmp_path / "review-1.json"
    _write_patch(path, scene, _edits())
    before = _hashes(folder)
    out = tmp_path / "patched" / "coop-fixture"

    code, stdout, err = _run(capsys, "apply", path, "--scenes", scenes, "--out", out)
    assert (code, err) == (0, "")
    assert stdout.splitlines() == [
        f"wrote a patched copy of scene coop-fixture to {out}: 9 boxes (1 edited, 1 added, "
        "1 deleted), 0 keyframes; the scene is unchanged",
        "1 camera image path written as recorded: they are relative to the scene's directory, "
        "and the image files were not copied",
    ]
    assert _hashes(folder) == before  # byte for byte, and no file added

    patched = apply_patch(scene, load_patch(read_document(path))).scene
    again = read_scene(out)
    assert again.annotations == patched.annotations
    assert again.annotations != scene.annotations
    assert again == replace(patched, objects=again.objects)
    assert set(again.objects) == set(patched.objects)
    assert again.point_clouds == scene.point_clouds and again.images == scene.images
    for name in ("manifest.json", "points.bin"):  # only the boxes differ from the scene
        assert (out / name).read_bytes() == (folder / name).read_bytes()

    marker = json.loads((out / "COMPLETE.json").read_text(encoding="utf-8"))
    assert marker == {
        "scene_id": "coop-fixture",
        "schema_version": SCHEMA_VERSION,
        "generator": COPY_GENERATOR,
        "patch": {
            "patch_id": "review-1",
            "scene_annotations_sha256": annotations_fingerprint(scene.annotations),
            "annotations_sha256": annotations_fingerprint(again.annotations),
        },
        "adapter": "fixture",
    }
    # The same files as the scene: the claim file became COMPLETE.json.
    assert sorted(item.name for item in out.iterdir()) == sorted(before)
    assert scene_directories(out.parent, require_complete=True) == [out]


def test_an_empty_folder_takes_the_copy_and_a_scene_without_a_marker_gets_no_adapter(
    tmp_path: Path,
) -> None:
    scenes = tmp_path / "scenes"
    scene, folder = _prepared(scenes)
    (folder / "COMPLETE.json").unlink()
    out = tmp_path / "empty"
    out.mkdir()
    patch = load_patch(new_patch(scene, "review-1"))
    patched = write_patched_copy(folder, patch, out)
    assert read_scene(out) == replace(patched.scene, objects=read_scene(out).objects)
    marker = json.loads((out / "COMPLETE.json").read_text(encoding="utf-8"))
    assert "adapter" not in marker
    assert marker["patch"]["annotations_sha256"] == marker["patch"]["scene_annotations_sha256"]


def test_a_copy_into_the_scene_its_contents_or_a_used_folder_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    scenes = tmp_path / "scenes"
    scene, folder = _prepared(scenes)
    path = tmp_path / "review-1.json"
    _write_patch(path, scene, _edits())
    dataset = tmp_path / "dataset"  # stands for the raw dataset a cluster scene links to
    dataset.mkdir()
    (folder / "raw").symlink_to(dataset, target_is_directory=True)
    (tmp_path / "to-scene").symlink_to(folder, target_is_directory=True)
    before = _hashes(folder)
    used = tmp_path / "used"
    used.mkdir()
    (used / "notes.txt").write_text("mine", encoding="utf-8")
    (tmp_path / "a-file").write_text("mine", encoding="utf-8")
    (tmp_path / "dangling").symlink_to(tmp_path / "nowhere")

    inside = (
        "is the folder of scene 'coop-fixture', inside it or reached through it. A patched copy "
        "is never written into the scene it is made from: choose a new folder outside it."
    )
    cases = {
        folder: inside,
        folder / "copy": inside,
        folder / "raw" / "copy": inside,  # inside as written, although the link leads out
        tmp_path / "to-scene" / "copy": inside,  # outside as written, inside through a link
        scenes / PATCHES_DIR: (
            f"is the folder of the patches of every scene in {scenes}, inside it or reached "
            "through it. A patched copy is never written into the patches folder: choose a new "
            "folder outside it."
        ),
        scenes / PATCHES_DIR / "coop-fixture" / "copy": "never written into the patches folder",
        scenes: "is not empty. A patched copy is written only into a new or empty folder",
        used: "is not empty",
        tmp_path / "a-file": "exists and is not a folder. Choose a new or empty folder.",
        tmp_path / "dangling": "exists and is not a folder",
    }
    for out, expected in cases.items():
        code, stdout, err = _run(capsys, "apply", path, "--scenes", scenes, "--out", out)
        assert (code, stdout) == (1, ""), out
        assert err.startswith(f"{out} ") and expected in err, err
    assert _hashes(folder) == before
    assert list(dataset.iterdir()) == []
    assert not (scenes / PATCHES_DIR).exists()
    assert [item.name for item in used.iterdir()] == ["notes.txt"]
    assert not (tmp_path / "nowhere").exists()


def test_the_raw_dataset_is_refused_however_the_path_is_written(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    scenes = tmp_path / "scenes"
    scene, folder = _prepared(scenes)
    path = tmp_path / "review-1.json"
    _write_patch(path, scene, _edits())
    datasets = tmp_path / "datasets"  # stands for a tree of raw datasets
    dataset = datasets / "v2x" / "test"  # the one the scene's raw link leads to
    dataset.mkdir(parents=True)
    (folder / "raw").symlink_to(dataset, target_is_directory=True)
    (tmp_path / "via").symlink_to(scenes, target_is_directory=True)
    before = _hashes(folder)
    raw = f"is the raw dataset that scene 'coop-fixture' links to ({dataset.resolve()}), inside it"
    own = "is the folder of scene 'coop-fixture', inside it or reached through it"
    up = folder / "raw" / ".." / ".."  # the system takes ".." after the link: in datasets/
    into_raw = f"{raw} or reached through it. A patched copy is never written into the raw dataset"
    cases = [
        (scenes, dataset / "copy", into_raw),  # the link's target, given directly
        (tmp_path / "via", folder / "raw" / "copy", own),  # --scenes through a link
        (scenes, up / "copy", own),
    ]
    for root, out, expected in cases:
        code, stdout, err = _run(capsys, "apply", path, "--scenes", root, "--out", out)
        assert (code, stdout) == (1, ""), out
        assert err.startswith(f"{out} {expected}"), err

    for patches, expected in ((dataset, raw), (dataset / "deeper", raw), (up, own)):
        with pytest.raises(PatchError) as caught:
            create_patch(scenes, scene, "review-1", patches=patches)
        assert str(caught.value).startswith(f"{patches / 'coop-fixture'} {expected}")
        assert str(caught.value).endswith("outside every scene and the raw dataset.")
    assert sorted(item.relative_to(datasets).as_posix() for item in datasets.rglob("*")) == [
        "v2x",
        "v2x/test",
    ]
    assert _hashes(folder) == before


def test_a_copy_or_patches_inside_another_prepared_scene_are_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    scenes = tmp_path / "scenes"
    scene, _folder = _prepared(scenes)
    _second, second = _prepared(scenes, replace(cooperative_scene(), scene_id="second"))
    before = _hashes(second)
    path = tmp_path / "review-1.json"
    _write_patch(path, scene, _edits())
    out = second / "copy"

    code, stdout, err = _run(capsys, "apply", path, "--scenes", scenes, "--out", out)
    assert (code, stdout) == (1, "")
    assert err.startswith(
        f"{out} is the folder of scene 'second', inside it or reached through it. A patched "
        "copy is never written into a prepared scene: choose a new folder outside every scene."
    )
    with pytest.raises(PatchError) as caught:
        create_patch(scenes, scene, "review-1", patches=second)
    assert str(caught.value).startswith(
        f"{second / 'coop-fixture'} is the folder of scene 'second', inside it or reached "
        "through it, and preparing the scene again can delete that folder with its patches"
    )
    assert _hashes(second) == before


def test_a_file_system_without_file_ids_compares_the_paths_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Some file systems report no file id (st_ino 0): every folder would look like every
    # other one, so file identity is not used there and a folder outside the scene is taken.
    scene, folder = _prepared(tmp_path / "scenes")
    patch = load_patch(new_patch(scene, "review-1"))
    real = Path.stat

    def without_ids(self: Path, *, follow_symlinks: bool = True) -> os.stat_result:
        info = real(self, follow_symlinks=follow_symlinks)
        times = (int(info.st_atime), int(info.st_mtime), int(info.st_ctime))
        fields = (info.st_mode, 0, info.st_dev, info.st_nlink, info.st_uid, info.st_gid)
        return os.stat_result((*fields, info.st_size, *times))

    monkeypatch.setattr(Path, "stat", without_ids)
    out = tmp_path / "copy" / "coop-fixture"
    write_patched_copy(folder, patch, out)
    assert (out / "COMPLETE.json").is_file()
    with pytest.raises(PatchError, match="is the folder of scene 'coop-fixture', inside it"):
        write_patched_copy(folder, patch, folder / "copy")
    assert not (folder / "copy").exists()


def test_a_folder_taken_while_the_scene_is_read_is_left_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene, folder = _prepared(tmp_path / "scenes")
    patch = load_patch(new_patch(scene, "review-1"))
    apply = files.apply_patch
    out = tmp_path / "copy"

    def another_writes(read: Scene, edits: Patch) -> PatchedScene:
        out.mkdir()  # passed the check as new; another command makes it meanwhile
        (out / "manifest.json").write_text("theirs", encoding="utf-8")
        return apply(read, edits)

    monkeypatch.setattr(files, "apply_patch", another_writes)
    with pytest.raises(PatchError) as caught:
        write_patched_copy(folder, patch, out)
    assert str(caught.value) == (
        f"{out} is not empty any more: something else wrote into it while the scene was read. "
        "Nothing was written into it; choose another folder."
    )
    assert [item.name for item in out.iterdir()] == ["manifest.json"]
    assert (out / "manifest.json").read_text(encoding="utf-8") == "theirs"

    empty = tmp_path / "empty"
    empty.mkdir()

    def another_claims(read: Scene, edits: Patch) -> PatchedScene:
        (empty / ".COMPLETE.json.tmp").write_text("", encoding="utf-8")  # a second copy's
        return apply(read, edits)

    monkeypatch.setattr(files, "apply_patch", another_claims)
    with pytest.raises(PatchError, match="is not empty any more: something else wrote"):
        write_patched_copy(folder, patch, empty)
    assert [item.name for item in empty.iterdir()] == [".COMPLETE.json.tmp"]


def test_a_copy_that_fails_part_way_has_no_complete_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene, folder = _prepared(tmp_path / "scenes")
    out = tmp_path / "copy" / "coop-fixture"

    def write_then_fail(patched: Scene, path: Path) -> None:
        (path / "manifest.json").write_text("{}", encoding="utf-8")
        raise ValueError("table refused")  # as pyarrow's ArrowInvalid, a ValueError

    monkeypatch.setattr(files, "write_scene", write_then_fail)
    with pytest.raises(PatchError) as caught:
        write_patched_copy(folder, load_patch(new_patch(scene, "review-1")), out)
    assert str(caught.value) == (
        f"cannot write the copy into {out} (table refused). What was written there is "
        "incomplete (it has no COMPLETE.json): delete it and try again."
    )
    assert not (out / "COMPLETE.json").exists()
    assert scene_directories(out.parent, require_complete=True) == []


def test_a_patch_that_cannot_be_applied_writes_no_copy(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    scenes = tmp_path / "scenes"
    scene, _folder = _prepared(scenes)
    path = tmp_path / "review-1.json"
    _write_patch(path, scene, [_edit("e1", "delete", "vehicle", 100_000, box={"track_id": "1"})])
    out = tmp_path / "copy"
    code, stdout, err = _run(capsys, "apply", path, "--scenes", scenes, "--out", out)
    assert (code, stdout) == (1, "")
    assert err.startswith("edit e1 (delete) cannot be applied: agent vehicle at 100000 us")
    assert not out.exists()

    other = tmp_path / "other.json"
    _write_patch(other, replace(scene, scene_id="elsewhere"), [])
    code, stdout, err = _run(capsys, "apply", other, "--scenes", scenes, "--out", out)
    assert (code, stdout) == (1, "") and "has no scene directory named 'elsewhere'" in err
    assert not out.exists()
