# SPDX-License-Identifier: Apache-2.0
"""One small synthetic raw dataset per label format, for the label export's tests.

No dataset bytes and no numbers from a real release. Every tree has two agents whose
sensor is rolled and pitched (DAIR-V2X-C: calibrations with a tilt), three or more boxes in
every label file of the first agent, headings close to half a turn, and fields that
Coperceive does not read.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import numpy as np
import yaml

from tests.griffin_release import write_release as write_griffin
from tests.opencood_release import AgentTrack, Box, SceneSpec, rotation, write_release

Corner = list[float]
#: A field Coperceive does not read, with a name and a value that a careless writer spoils.
NOTE_KEY, NOTE = "n\u00f6te: #1", "\u00e9t\u00e9 'q' \"d\" $HOME \u2192"


@dataclass(frozen=True)
class Release:
    adapter: str
    root: Path
    scene_id: str
    params: dict[str, str]


def _opencood(root: Path, adapter: str) -> Release:
    boxes = [
        Box(7, (12.0, 30.0, 0.2), (1.5, 179.5, -2.0), (0.5, -0.1, 0.75), speed=3.5),
        Box(21, (16.5, 22.0, 0.1), (0.0, -91.0, 0.0), (0.0, 0.0, 0.8), (2.1, 0.9, 0.8)),
        Box(300, (3.0, 41.0, 0.0), (-3.0, 12.25, 4.0), (-0.3, 0.2, 0.9), (5.0, 1.3, 1.7), 9.0),
    ]
    first = [((10.0, 20.0 + 2.0 * i, 1.9), (2.0, 90.0, -3.0)) for i in range(3)]
    second = [((30.0, 40.0 - 1.5 * i, 2.1), (-1.0, -170.0, 1.0)) for i in range(3)]
    names = ("0", "1") if adapter == "v2v4real" else ("641", "650")
    pictures = adapter in ("opv2v", "v2xset")
    agents = [
        AgentTrack(names[0], first, boxes, cameras=pictures),
        AgentTrack(names[1], second, boxes[1:], cameras=pictures),
    ]
    scene = SceneSpec("2021_08_16_22_26_54", agents)
    split = "train" if adapter == "v2v4real" else "validate"
    form = "matrix" if adapter == "v2v4real" else "six"
    write_release(root, split, [scene], pose_form=form)
    for path in sorted((root / split).glob("*/*/*.yaml")):
        record = cast(dict[str, Any], yaml.safe_load(path.read_text(encoding="utf-8")))
        vehicles = cast(dict[int, dict[str, Any]], record["vehicles"])
        if adapter == "v2v4real":
            # numpy values through PyYAML's full dumper, as some releases hold them.
            record["gps"] = [np.float64(39.5), np.float64(-83.25)]
            for entry in vehicles.values():
                entry.update(ass_id=-1, obj_type="Car", speed=np.float64(entry["speed"]))
        if adapter == "v2x-real":
            for entry, name in zip(vehicles.values(), ("PoliceCar", "Truck", "Tram"), strict=False):
                entry["obj_type"] = name
        record[NOTE_KEY] = vehicles[300][NOTE_KEY] = NOTE
        text = yaml.dump(record, Dumper=yaml.Dumper, allow_unicode=True)
        path.write_text(text, encoding="utf-8")
    return Release(adapter, root, scene.name, {"split": split})


def dair_corners(
    centre: tuple[float, float, float],
    size: tuple[float, float, float],
    angles: tuple[float, float, float],
) -> list[Corner]:
    """Eight world corners in the adapter's ring; ``angles`` are roll, yaw, pitch."""
    r = rotation(*angles)
    out: list[Corner] = []
    for z in (-0.5, 0.5):
        for x, y in ((-0.5, -0.5), (0.5, -0.5), (0.5, 0.5), (-0.5, 0.5)):
            p = (x * size[0], y * size[1], z * size[2])
            out.append([centre[i] + sum(r[i][k] * p[k] for k in range(3)) for i in range(3)])
    return out


def _dair_label(kind: str, corners: list[Corner]) -> dict[str, Any]:
    return {
        "type": kind,
        "occluded_state": 1,
        "2d_box": {"xmin": 1.5, "ymin": 2.0, "xmax": 3.0, "ymax": 4.0},
        "3d_location": {"x": 1.0, "y": 2.0, "z": 3.0},
        "rotation": 0.25,
        "world_8_points": corners,
        "system_error_offset": {"delta_x": 0.125, "delta_y": -0.5},
    }


def _dair(root: Path) -> Release:
    cvi, anno = root / "cooperative-vehicle-infrastructure", root / "DAIR-V2X-C_Complemented_Anno"
    r = rotation(1.0, 35.0, -2.0)
    rows: dict[str, list[dict[str, str]]] = {"vehicle": [], "infrastructure": [], "coop": []}

    def write(path: Path, value: object) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")

    for index, frame in enumerate(("000101", "000102")):
        for side, calibration in (
            ("vehicle", ("lidar_to_novatel", "novatel_to_world")),
            ("infrastructure", ("virtuallidar_to_world",)),
        ):
            cloud = f"{side}-side/velodyne/{frame}.pcd"
            (cvi / cloud).parent.mkdir(parents=True, exist_ok=True)
            (cvi / cloud).write_text(
                "VERSION 0.7\nFIELDS x y z\nSIZE 4 4 4\nTYPE F F F\nCOUNT 1 1 1\nWIDTH 1\n"
                "HEIGHT 1\nVIEWPOINT 0 0 0 1 0 0 0\nPOINTS 1\nDATA ascii\n1 2 3\n",
                encoding="utf-8",
            )
            stamp = str(1_000_000 + 100_000 * index + (7_000 if side != "vehicle" else 0))
            row = {"pointcloud_path": cloud, "pointcloud_timestamp": stamp, "batch_id": "12"}
            for name in calibration:
                own = f"{side}-side/calib/{name}/{frame}.json"
                world = name.endswith("world")
                place = [440_000.0 + index, 4_420_000.0, 20.0] if world else [0.0, 0.0, 0.0]
                write(cvi / own, {"rotation": r, "translation": place})
                row[f"calib_{name}_path"] = own
            rows[side].append(row)
        rows["coop"].append({"cooperative_label_path": f"cooperative/label_world/{frame}.json"})
        near = (440_010.0, 4_420_005.0, 20.5)
        east, west = (440_030.0, 4_419_990.0, 21.0), (439_980.0, 4_420_050.0, 21.5)
        labels = [
            _dair_label("Car", dair_corners(near, (1.8, 4.3, 1.5), (0.7, 179.9, -0.4))),
            _dair_label("Van", dair_corners(east, (1.9, 5.1, 2.0), (0, -60, 0))),
            _dair_label("Bus", dair_corners(west, (2.6, 11.0, 3.1), (0, 15, 0))),
        ]
        labels[0]["world_8_points"][6][0] += 0.03  # corners that are not quite a box
        labels[2][NOTE_KEY] = NOTE
        write(cvi / f"cooperative/label_world/{frame}.json", labels)
        if index == 0:  # the complemented file is used where there is one
            again = anno / f"new_labels/cooperative_label/label_world/{frame}.json"
            truck = _dair_label("Truck", dair_corners(near, (2.5, 8.0, 3.0), (0, 4, 0)))
            write(again, [*labels, truck])
    write(cvi / "vehicle-side/data_info.json", rows["vehicle"])
    write(cvi / "infrastructure-side/data_info.json", rows["infrastructure"])
    write(cvi / "cooperative/data_info.json", rows["coop"])
    write(anno / "val.json", ["000101", "000102"])
    return Release("dair-v2x-c", root, "12", {"split": "val"})


def _griffin(root: Path) -> Release:
    write_griffin(root, {"scene-a": [40, 41]}, lidar=False)
    for side, tilt in (("vehicle-side", 2.0), ("drone-side", -15.0)):
        for frame in (40, 41):
            path = root / side / "pose" / f"{frame:06d}.json"
            pose = json.loads(path.read_text(encoding="utf-8"))
            pose.update(x=5.0 + frame, roll=tilt, pitch=-tilt / 2.0, yaw=178.0)
            path.write_text(json.dumps(pose), encoding="utf-8")
    lines = [
        "car 10.50 -3 0.5 4 2 1.5 0.5 -1.0 179.75 7 0.80",
        "",
        "pedestrian 4.25 6 0.9 0.6 0.6 1.8 0 0 -90 12 1.0",
        "truck -20.125 1.5 1.6 9.0 2.6 3.2 1 2 3 31",
    ]
    for side in ("vehicle-side", "drone-side"):
        for frame in (40, 41):
            text = "\n".join(lines) + "\n"
            if side == "drone-side" and frame == 41:
                text = "car 1 2 -30 4 2 1.5 45 7\r\n"
            (root / side / "label" / f"{frame:06d}.txt").write_bytes(text.encode("utf-8"))
    return Release("griffin", root, "scene-a", {"subset": "25m"})


def _generic(root: Path, handedness: str) -> Release:
    agents: list[dict[str, Any]] = []
    for agent, roll in (("ego", 3.0), ("mast", -6.0)):
        folder = root / "agents" / agent
        folder.mkdir(parents=True)
        poses = "timestamp_us,x,y,z,roll_deg,pitch_deg,yaw_deg\n"
        poses += "".join(f"{t},{t / 1e5},4.0,1.5,{roll},2.0,170\n" for t in (0, 100_000))
        (folder / "poses.csv").write_text(poses, encoding="utf-8")
        boxes = "timestamp_us,note,track_id,category,x,y,z,length,width,height,yaw_deg\n"
        for t in (0, 100_000):
            boxes += f'{t},"a, b",1,car,10.50,-1.75,0.8,4.0,2.0,1.6,179.9\n'
            boxes += f"{t},,2,\u00e9l\u00e9ment,20.0,3,0.9,0.5,0.6,1.8,-45\n"
            boxes += f"{t},,,cone,2.0,1.0,0.2,0.3,0.3,0.4,0\n"
        (folder / "boxes.csv").write_text(boxes, encoding="utf-8")
        entry: dict[str, Any] = {"id": agent, "role": "vehicle"}
        entry["poses"] = f"agents/{agent}/poses.csv"
        entry["boxes"] = f"agents/{agent}/boxes.csv"
        lidar = f"agents/{agent}/lidar/{{frame:06d}}.bin"
        entry["sensors"] = [{"id": "lidar", "modality": "lidar", "files": lidar}]
        agents.append(entry)
    scene: dict[str, Any] = {"schema": "coperceive-generic-1", "scene_id": "own-scene"}
    scene.update(handedness=handedness, frame_rate_hz=10, frame_count=2, agents=agents)
    (root / "scene.yaml").write_text(yaml.safe_dump(scene), encoding="utf-8")
    return Release("generic", root, "own-scene", {})


RELEASES: dict[str, Callable[[Path], Release]] = {
    "opv2v": lambda root: _opencood(root, "opv2v"),
    "v2xset": lambda root: _opencood(root, "v2xset"),
    "v2v4real": lambda root: _opencood(root, "v2v4real"),
    "v2x-real": lambda root: _opencood(root, "v2x-real"),
    "dair-v2x-c": _dair,
    "griffin": _griffin,
    "generic": lambda root: _generic(root, "right"),
    "generic, left-handed": lambda root: _generic(root, "left"),
}
