# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import json
import struct
from pathlib import Path

import numpy as np
import pytest
from coperceive.adapters.readers.calib import pinhole_from_matrix
from coperceive.adapters.readers.lidar import LidarError, read_bin_f32, read_pcd, read_ply
from coperceive.adapters.readers.records import (
    FieldError,
    get_field,
    read_csv_rows,
    read_json_record,
    read_json_table,
    read_text_rows,
    read_yaml_record,
)


def test_get_field_walks_dotted_keys_and_list_indices() -> None:
    record = {"info": {"frames": ["000001", "000002"], "calib": [{"m": 3}]}}
    assert get_field(record, "info.frames") == ["000001", "000002"]
    assert get_field(record, "info.frames.1") == "000002"
    assert get_field(record, "info.calib.0.m") == 3
    with pytest.raises(FieldError, match="info.nope"):
        get_field(record, "info.nope")
    with pytest.raises(FieldError, match="info.frames.5"):
        get_field(record, "info.frames.5")


def test_json_and_yaml_records(tmp_path: Path) -> None:
    (tmp_path / "p.json").write_text('{"x": 1.5, "timestamp": 7}', encoding="utf-8")
    (tmp_path / "p.yaml").write_text("x: 1.5\ntimestamp: 7\n", encoding="utf-8")
    assert read_json_record(tmp_path / "p.json") == {"x": 1.5, "timestamp": 7}
    assert read_yaml_record(tmp_path / "p.yaml") == {"x": 1.5, "timestamp": 7}
    (tmp_path / "list.json").write_text("[1, 2]", encoding="utf-8")
    with pytest.raises(FieldError, match="object"):
        read_json_record(tmp_path / "list.json")


def test_json_table_is_a_list_of_records(tmp_path: Path) -> None:
    rows = [{"token": "a", "x": 1}, {"token": "b", "x": 2}]
    (tmp_path / "t.json").write_text(json.dumps(rows), encoding="utf-8")
    assert read_json_table(tmp_path / "t.json") == rows
    (tmp_path / "bad.json").write_text('{"token": "a"}', encoding="utf-8")
    with pytest.raises(FieldError, match="list"):
        read_json_table(tmp_path / "bad.json")


def test_csv_rows_use_the_header(tmp_path: Path) -> None:
    (tmp_path / "poses.csv").write_text("frame,x,y\n1,0.5,2\n2,1.5,3\n", encoding="utf-8")
    rows = read_csv_rows(tmp_path / "poses.csv")
    assert rows == [{"frame": "1", "x": "0.5", "y": "2"}, {"frame": "2", "x": "1.5", "y": "3"}]


def test_text_rows_split_on_whitespace_and_skip_blank_lines(tmp_path: Path) -> None:
    (tmp_path / "l.txt").write_text("car 1 2\n\n  truck 3 4  \n", encoding="utf-8")
    assert read_text_rows(tmp_path / "l.txt") == [["car", "1", "2"], ["truck", "3", "4"]]


def _xyzi(count: int, blob: bytes) -> list[tuple[float, ...]]:
    assert len(blob) == count * 16
    return [struct.unpack_from("<4f", blob, i * 16) for i in range(count)]


def test_ascii_ply_matches_struct_packing(tmp_path: Path) -> None:
    text = (
        "ply\nformat ascii 1.0\nelement vertex 2\n"
        "property float32 x\nproperty float32 y\nproperty float32 z\nproperty float32 I\n"
        "end_header\n1.1 0 0 0.25\n0.1 0.2 0.3 0.7\n"
    )
    (tmp_path / "a.ply").write_text(text, encoding="utf-8")
    count, blob = read_ply(
        tmp_path / "a.ply", fields={"x": "x", "y": "y", "z": "z", "intensity": "I"}
    )
    assert count == 2
    assert blob == struct.pack("<8f", 1.1, 0, 0, 0.25, 0.1, 0.2, 0.3, 0.7)


def test_ascii_ply_picks_named_columns_in_any_order(tmp_path: Path) -> None:
    text = (
        "ply\nformat ascii 1.0\nelement vertex 1\n"
        "property float intensity\nproperty float z\nproperty float y\nproperty float x\n"
        "end_header\n9 3 2 1\n"
    )
    (tmp_path / "b.ply").write_text(text, encoding="utf-8")
    count, blob = read_ply(
        tmp_path / "b.ply", fields={"x": "x", "y": "y", "z": "z", "intensity": "intensity"}
    )
    assert _xyzi(count, blob) == [(1.0, 2.0, 3.0, 9.0)]


def test_binary_ply_and_intensity_fill(tmp_path: Path) -> None:
    header = (
        "ply\nformat binary_little_endian 1.0\nelement vertex 2\n"
        "property float x\nproperty float y\nproperty float z\nproperty uchar flag\n"
        "end_header\n"
    ).encode("ascii")
    body = struct.pack("<fffB", 1, 2, 3, 1) + struct.pack("<fffB", 4, 5, 6, 0)
    (tmp_path / "c.ply").write_bytes(header + body)
    count, blob = read_ply(
        tmp_path / "c.ply", fields={"x": "x", "y": "y", "z": "z"}, intensity_fill=0.0
    )
    assert _xyzi(count, blob) == [(1.0, 2.0, 3.0, 0.0), (4.0, 5.0, 6.0, 0.0)]
    with pytest.raises(LidarError, match="intensity"):
        read_ply(tmp_path / "c.ply", fields={"x": "x", "y": "y", "z": "z"})
    with pytest.raises(LidarError, match="property"):
        read_ply(tmp_path / "c.ply", fields={"x": "x", "y": "y", "z": "nope"}, intensity_fill=0.0)


def test_pcd_ascii_and_binary(tmp_path: Path) -> None:
    header = (
        "# .PCD v0.7\nVERSION 0.7\nFIELDS x y z intensity\nSIZE 4 4 4 4\nTYPE F F F F\n"
        "COUNT 1 1 1 1\nWIDTH 2\nHEIGHT 1\nVIEWPOINT 0 0 0 1 0 0 0\nPOINTS 2\n"
    )
    (tmp_path / "a.pcd").write_text(
        header + "DATA ascii\n1 2 3 0.5\n4 5 6 0.25\n", encoding="utf-8"
    )
    fields = {"x": "x", "y": "y", "z": "z", "intensity": "intensity"}
    count, blob = read_pcd(tmp_path / "a.pcd", fields=fields)
    assert _xyzi(count, blob) == [(1.0, 2.0, 3.0, 0.5), (4.0, 5.0, 6.0, 0.25)]
    (tmp_path / "b.pcd").write_bytes(
        (header + "DATA binary\n").encode("ascii") + struct.pack("<8f", 1, 2, 3, 0.5, 4, 5, 6, 0.25)
    )
    assert read_pcd(tmp_path / "b.pcd", fields=fields) == (count, blob)
    (tmp_path / "c.pcd").write_bytes((header + "DATA binary_compressed\n").encode("ascii"))
    with pytest.raises(LidarError, match="binary_compressed"):
        read_pcd(tmp_path / "c.pcd", fields=fields)


# Colours as 0xAARRGGBB. The last two are a subnormal float and, with its opaque alpha, a
# signalling NaN: both keep their bytes only when nothing computes with them as numbers.
COLOURS = (0x00C81E05, 0x00FF00FF, 0x0010F0E0, 0xFF810203)


def _coloured_pcd(field: str, kind: str, mode: str, colours: tuple[int, ...]) -> bytes:
    """Points (i, 0, 0) with a packed colour of TYPE ``kind`` (F, U or I) and SIZE 4."""
    header = (
        f"# .PCD v0.7\nVERSION 0.7\nFIELDS x y z {field}\nSIZE 4 4 4 4\nTYPE F F F {kind}\n"
        f"COUNT 1 1 1 1\nWIDTH {len(colours)}\nHEIGHT 1\nVIEWPOINT 0 0 0 1 0 0 0\n"
        f"POINTS {len(colours)}\nDATA {mode}\n"
    ).encode("ascii")
    if mode == "binary":
        return header + b"".join(struct.pack("<fffI", i, 0, 0, c) for i, c in enumerate(colours))
    code = {"F": "<f", "U": "<I", "I": "<i"}[kind]
    values = [struct.unpack(code, struct.pack("<I", colour))[0] for colour in colours]
    form = ".10g" if kind == "F" else "d"
    return header + "".join(f"{i} 0 0 {v:{form}}\n" for i, v in enumerate(values)).encode("ascii")


@pytest.mark.parametrize("mode", ["ascii", "binary"])
@pytest.mark.parametrize("kind", ["F", "U", "I"])
@pytest.mark.parametrize(("channel", "shift"), [("red", 16), ("green", 8), ("blue", 0)])
def test_pcd_intensity_from_one_channel_of_a_packed_colour(
    tmp_path: Path, mode: str, kind: str, channel: str, shift: int
) -> None:
    # The text of a NaN does not hold its bytes, so an ASCII float cannot carry the last one.
    colours = COLOURS[:3] if (mode, kind) == ("ascii", "F") else COLOURS
    (tmp_path / "a.pcd").write_bytes(_coloured_pcd("rgba", kind, mode, colours))
    count, blob = read_pcd(
        tmp_path / "a.pcd",
        fields={"x": "x", "y": "y", "z": "z"},
        intensity_channel=("rgba", channel),
    )
    values = [(colour >> shift & 255) / 255 for colour in colours]
    expected = b"".join(struct.pack("<4f", i, 0, 0, v) for i, v in enumerate(values))
    assert (count, blob) == (len(colours), expected)


def test_pcd_intensity_channel_refuses_a_file_that_has_no_packed_colour(tmp_path: Path) -> None:
    path = tmp_path / "a.pcd"
    xyz = {"x": "x", "y": "y", "z": "z"}

    def refused(data: bytes, field: str = "rgb") -> str:
        path.write_bytes(data)
        with pytest.raises(LidarError) as caught:
            read_pcd(path, fields=xyz, intensity_channel=(field, "red"))
        return str(caught.value)

    good = _coloured_pcd("rgb", "F", "ascii", COLOURS[:1])
    missing = refused(good, "rgba")
    assert "no field 'rgba' to take the intensity from; the file has x y z rgb" in missing
    assert "original point files" in missing
    wide = good.replace(b"SIZE 4 4 4 4", b"SIZE 4 4 4 8")
    assert "field 'rgb' has TYPE F and SIZE 8" in refused(wide)
    # A NaN, a fraction and a negative number are not the text of a colour of that TYPE.
    lost = _coloured_pcd("rgb", "F", "ascii", COLOURS[3:])
    assert "not a packed colour" in refused(lost)
    unsigned = _coloured_pcd("rgb", "U", "ascii", (7,))
    for text in (b"0 0 0 7.5\n", b"0 0 0 -7\n"):
        assert "not a packed colour" in refused(unsigned.replace(b"0 0 0 7\n", text))


def test_pcd_ascii_bytes_match_python_float_for_every_spelling(tmp_path: Path) -> None:
    """The fast ASCII parse gives struct.pack('<f', float(token)) for each value."""
    rng = np.random.default_rng(11)
    tokens = [
        "-0", "0.0", "1e-45", "3.4028235e38", "1e400", "-1e400", "nan", "inf", "-inf",
        "1.00000005", "0.1", "16777217", "+2.5", "7.", ".5", "1E3",
    ]  # fmt: skip
    for value in rng.uniform(-200, 200, 4000):
        tokens.append(f"{value:.{int(rng.integers(0, 10))}f}")
        tokens.append(f"{value:.7e}")
    tokens = tokens[: len(tokens) // 4 * 4]
    count = len(tokens) // 4
    header = (
        "# .PCD v0.7\nVERSION 0.7\nFIELDS x y z intensity\nSIZE 4 4 4 4\nTYPE F F F F\n"
        f"COUNT 1 1 1 1\nWIDTH {count}\nHEIGHT 1\nVIEWPOINT 0 0 0 1 0 0 0\nPOINTS {count}\n"
    )
    rows = "\n".join(" ".join(tokens[i : i + 4]) for i in range(0, len(tokens), 4))
    (tmp_path / "a.pcd").write_text(header + "DATA ascii\n" + rows + "\n", encoding="utf-8")
    fields = {"x": "x", "y": "y", "z": "z", "intensity": "intensity"}
    got_count, blob = read_pcd(tmp_path / "a.pcd", fields=fields)
    assert got_count == count
    assert blob == b"".join(struct.pack("<f", float(token)) for token in tokens)
    # A bad token is still an error, as with float().
    (tmp_path / "b.pcd").write_text(
        header.replace(f"POINTS {count}", "POINTS 1") + "DATA ascii\n1 2 x 4\n", encoding="utf-8"
    )
    with pytest.raises(ValueError):
        read_pcd(tmp_path / "b.pcd", fields=fields)


def test_bin_f32_with_stride_and_offsets(tmp_path: Path) -> None:
    points = np.array([[1, 2, 3, 0.5, 9], [4, 5, 6, 0.25, 9]], dtype=np.float32)
    (tmp_path / "a.bin").write_bytes(points.tobytes())
    count, blob = read_bin_f32(
        tmp_path / "a.bin", stride=5, offsets={"x": 0, "y": 1, "z": 2, "intensity": 3}
    )
    assert _xyzi(count, blob) == [(1.0, 2.0, 3.0, 0.5), (4.0, 5.0, 6.0, 0.25)]
    (tmp_path / "bad.bin").write_bytes(b"\x00" * 18)
    with pytest.raises(LidarError, match="multiple"):
        read_bin_f32(
            tmp_path / "bad.bin", stride=4, offsets={"x": 0, "y": 1, "z": 2, "intensity": 3}
        )


def test_pinhole_from_matrix() -> None:
    assert pinhole_from_matrix([[700, 0, 960], [0, 710, 540], [0, 0, 1]]) == (
        700.0,
        710.0,
        960.0,
        540.0,
    )
    with pytest.raises(ValueError, match="3x3"):
        pinhole_from_matrix([[1, 2], [3, 4]])
