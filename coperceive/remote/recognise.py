# SPDX-License-Identifier: Apache-2.0
"""What a raw dataset folder is, from directory listings only.

Shared by ``coperceive dataset detect`` and the folder scan behind the desktop's
Servers browser ("Recognised as"). It must stay light on a login node: no
dataset modules are imported, no data file is read, and every listing is
bounded. A folder it cannot place is left unrecognised (``None``), never guessed.
"""

from __future__ import annotations

import os
from collections.abc import Collection
from pathlib import Path

SPLITS = {
    "opv2v": ("train", "validate", "test", "test_culver_city"),
    "v2xset": ("train", "validate", "test"),
    "v2v4real": ("train", "test"),
    "dair-v2x-c": ("train", "val"),
}
GRIFFIN_SUBSETS = ("25m", "40m", "55m", "random")
DETECT_PROBE_SCENES = 8
# The scan labels many folders at once: fewer scenes probed per folder.
SCAN_PROBE_SCENES = 3
CHECKPOINT_SUFFIXES = (".pth", ".pt", ".ckpt")
_LISTING_LIMIT = 200


def scene_dirs(split_dir: Path, limit: int) -> list[str]:
    """Scene directory names in a split, from one listing (no per-entry stat)."""
    names: list[str] = []
    with os.scandir(split_dir) as entries:
        for entry in entries:
            if entry.name.startswith(".") or not entry.is_dir():
                continue
            names.append(entry.name)
            if len(names) >= limit:
                break
    return sorted(names)


def is_v2xset(
    raw_root: Path, scenes: list[str], split: str, probe: int = DETECT_PROBE_SCENES
) -> bool:
    """V2XSet scenes carry a roadside unit as agent ``-1``; OPV2V's never do."""
    for scene in scenes[:probe]:
        try:
            with os.scandir(raw_root / split / scene) as agents:
                if any(agent.name == "-1" and agent.is_dir() for agent in agents):
                    return True
        except OSError:
            continue
    return False


def is_v2v4real(
    raw_root: Path, scenes: list[str], split: str, probe: int = DETECT_PROBE_SCENES
) -> bool:
    """V2V4Real scenarios start ``testoutput_CAV_data_`` and hold vehicle agents 0/1."""
    for scene in scenes[:probe]:
        if not scene.startswith("testoutput_CAV_data_"):
            continue
        try:
            with os.scandir(raw_root / split / scene) as agents:
                names = {agent.name for agent in agents if agent.is_dir()}
        except OSError:
            continue
        if "0" in names and "1" in names:
            return True
    return False


def is_dair_v2x_c(folder: Path) -> bool:
    cvi = folder / "cooperative-vehicle-infrastructure"
    return (cvi / "cooperative" / "data_info.json").is_file() or (
        folder / "cooperative" / "data_info.json"
    ).is_file()


def is_griffin(folder: Path) -> bool:
    return (folder / "vehicle-side" / "scene_infos.json").is_file() and (
        folder / "drone-side" / "scene_infos.json"
    ).is_file()


def _opencood(folder: Path) -> tuple[str, list[str]] | None:
    """("OPV2V" or "V2XSet", the splits present) for a raw OpenCOOD release root."""
    splits = [name for name in SPLITS["opv2v"] if (folder / name).is_dir()]
    if not splits:
        return None
    try:
        scenes = scene_dirs(folder / splits[0], SCAN_PROBE_SCENES)
    except OSError:
        return None
    if not scenes:
        return None
    if is_v2xset(folder, scenes, splits[0], SCAN_PROBE_SCENES):
        name = "V2XSet"
    elif is_v2v4real(folder, scenes, splits[0], SCAN_PROBE_SCENES):
        name = "V2V4Real"
    else:
        name = "OPV2V"
    return name, splits


def recognise(folder: Path, *, file_names: Collection[str] | None = None) -> str | None:
    """A short label for a folder, or None when nothing here says what it is.

    ``file_names`` (the folder's own file names, from a listing the caller already
    read) makes it target-only, for the shallow browse scan: the folder is not
    listed again and its child folders are not probed, so an "OpenCOOD root"
    (which needs every child probed) is not recognised; checkpoints are counted
    from these names. Only the folder's own markers and splits are checked.
    """
    try:
        if (folder / "scene.yaml").is_file():
            return "Generic multi-view"
        if is_dair_v2x_c(folder):
            return "DAIR-V2X-C · train, val"
        if is_griffin(folder):
            return "Griffin"
        subsets = [name for name in GRIFFIN_SUBSETS if is_griffin(folder / name)]
        if subsets:
            return f"Griffin · {', '.join(subsets)}"
        found = _opencood(folder)
        if found:
            return f"{found[0]} · {', '.join(found[1])}"
        if folder.name in SPLITS["opv2v"]:
            parent = _opencood(folder.parent)
            if parent:
                return f"{parent[0]} · {folder.name} split"
        if file_names is not None:
            checkpoints = sum(
                1
                for name in file_names
                if not name.startswith(".") and name.endswith(CHECKPOINT_SUFFIXES)
            )
            return f"Checkpoints · {checkpoints}" if checkpoints else None
        datasets = 0
        checkpoints = 0
        with os.scandir(folder) as entries:
            for index, entry in enumerate(entries):
                if index >= _LISTING_LIMIT:
                    break
                if entry.name.startswith("."):
                    continue
                if entry.is_dir() and datasets < 10 and _opencood(Path(entry.path)):
                    datasets += 1
                elif entry.name.endswith(CHECKPOINT_SUFFIXES):
                    checkpoints += 1
        if datasets >= 2:
            return f"OpenCOOD root · {datasets} datasets"
        if checkpoints:
            return f"Checkpoints · {checkpoints}"
    except OSError:
        return None
    return None
