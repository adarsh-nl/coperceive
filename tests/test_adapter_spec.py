# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from coperceive.adapters.spec import SpecError, builtin_manifest_path, load_manifest


def _griffin() -> dict[str, object]:
    return yaml.safe_load(builtin_manifest_path("griffin").read_text(encoding="utf-8"))


def _write(tmp_path: Path, payload: dict[str, object]) -> Path:
    path = tmp_path / "m.yaml"
    path.write_text(yaml.safe_dump(payload), encoding="utf-8")
    return path


def test_griffin_manifest_loads() -> None:
    spec = load_manifest(builtin_manifest_path("griffin"))
    assert spec.adapter == "griffin"
    assert spec.spec_version == 1
    assert spec.params["subset"].allowed == ("25m", "40m", "55m", "random")
    assert spec.clock.scale_us == 100000
    assert spec.clock.scale_note.startswith("Griffin pose")
    assert spec.scenes.index is not None
    assert spec.scenes.index.must_equal == ("drone-side/scene_infos.json",)
    assert [agent.id for agent in spec.agents.fixed] == ["vehicle", "drone"]
    assert spec.agents.fixed[1].type.value == "uav"
    assert spec.conventions.body_axes == "FLU"
    assert spec.streams.poses.matrix is None
    assert spec.streams.poses.rotation is not None
    assert spec.streams.poses.rotation.euler is not None
    assert spec.streams.poses.rotation.euler.order == "zyx"
    assert spec.streams.boxes is not None
    assert 9 in spec.streams.boxes.variants
    assert spec.streams.boxes.rotation.missing_angles is not None
    assert spec.streams.lidar is not None
    assert spec.streams.lidar.fields["intensity"] == "I"
    assert spec.checks.required_per_sample == ("poses", "boxes")
    assert spec.report.variant_counts == "boxes"


def test_unknown_key_names_its_path(tmp_path: Path) -> None:
    payload = _griffin()
    payload["streams"]["boxes"]["colour"] = "red"  # type: ignore[index]
    with pytest.raises(SpecError, match=r"streams\.boxes: unknown key 'colour'"):
        load_manifest(_write(tmp_path, payload))


def test_missing_scale_note_is_an_error(tmp_path: Path) -> None:
    payload = _griffin()
    del payload["clock"]["scale_note"]  # type: ignore[index]
    with pytest.raises(SpecError, match=r"clock\.scale_note"):
        load_manifest(_write(tmp_path, payload))


def test_frame_clock_needs_scale_us(tmp_path: Path) -> None:
    payload = _griffin()
    del payload["clock"]["scale_us"]  # type: ignore[index]
    with pytest.raises(SpecError, match=r"clock\.scale_us"):
        load_manifest(_write(tmp_path, payload))


def test_bad_template_placeholder_is_reported_at_its_key(tmp_path: Path) -> None:
    payload = _griffin()
    payload["streams"]["poses"]["path"] = "{agent_root}/pose/{nope}.json"  # type: ignore[index]
    with pytest.raises(SpecError, match=r"streams\.poses\.path.*unknown placeholder"):
        load_manifest(_write(tmp_path, payload))


def test_a_param_can_be_a_template_placeholder(tmp_path: Path) -> None:
    payload = _griffin()
    payload["streams"]["poses"]["path"] = "{subset}/{agent_root}/pose/{frame:06d}.json"  # type: ignore[index]
    spec = load_manifest(_write(tmp_path, payload))
    assert "subset" in spec.streams.poses.path.placeholders


def test_rotation_needs_exactly_one_encoding(tmp_path: Path) -> None:
    payload = _griffin()
    payload["streams"]["poses"]["rotation"]["quaternion"] = {"fields": ["a", "b", "c", "d"]}  # type: ignore[index]
    with pytest.raises(SpecError, match=r"streams\.poses\.rotation: exactly one"):
        load_manifest(_write(tmp_path, payload))


def test_v2v4real_reads_the_pose_as_one_4x4_matrix() -> None:
    poses = load_manifest(builtin_manifest_path("v2v4real")).streams.poses
    assert poses.matrix is not None
    assert (poses.matrix.field, poses.matrix.shape, poses.matrix.column_major) == (
        "lidar_pose",
        "4x4",
        False,
    )
    assert poses.translation is None and poses.rotation is None


def test_pose_matrix_replaces_translation_and_rotation(tmp_path: Path) -> None:
    payload = _griffin()
    poses = payload["streams"]["poses"]  # type: ignore[index]
    poses["matrix"] = {"field": "pose", "shape": "4x4"}  # type: ignore[index]
    with pytest.raises(SpecError, match=r"streams\.poses: matrix replaces translation"):
        load_manifest(_write(tmp_path, payload))
    del poses["translation"], poses["rotation"]  # type: ignore[attr-defined]
    assert load_manifest(_write(tmp_path, payload)).streams.poses.matrix is not None
    poses["matrix"] = {"field": "pose", "shape": "3x4"}  # type: ignore[index]
    with pytest.raises(
        SpecError, match=r"streams\.poses\.matrix\.shape: a pose matrix must be 4x4"
    ):
        load_manifest(_write(tmp_path, payload))


def test_zero_fill_needs_a_reason(tmp_path: Path) -> None:
    payload = _griffin()
    del payload["streams"]["boxes"]["rotation"]["missing_angles"]["reason"]  # type: ignore[index]
    with pytest.raises(SpecError, match=r"missing_angles\.reason"):
        load_manifest(_write(tmp_path, payload))


def _lidar_payload(**lidar: object) -> dict[str, object]:
    """The OPV2V manifest with other lidar keys; a key given as None is left out."""
    payload = yaml.safe_load(builtin_manifest_path("opv2v").read_text(encoding="utf-8"))
    stream = {**payload["streams"]["lidar"], **lidar}
    payload["streams"]["lidar"] = {key: value for key, value in stream.items() if value is not None}
    return payload


def test_the_intensity_can_be_one_channel_of_a_packed_colour(tmp_path: Path) -> None:
    for name in ("opv2v", "v2v4real", "v2xset"):
        lidar = load_manifest(builtin_manifest_path(name)).streams.lidar
        assert lidar is not None
        assert lidar.intensity_channel == ("rgb", "red")
        assert lidar.intensity_fill is None
    payload = _lidar_payload(intensity={"field": "rgba", "channel": "blue"})
    lidar = load_manifest(_write(tmp_path, payload)).streams.lidar
    assert lidar is not None and lidar.intensity_channel == ("rgba", "blue")


@pytest.mark.parametrize(
    ("lidar", "message"),
    [
        (
            {"intensity": {"field": "rgb", "channel": "alpha"}},
            r"lidar\.intensity\.channel: expected one of red, green, blue, got 'alpha'",
        ),
        ({"intensity": {"field": "rgb"}}, r"lidar\.intensity\.channel: required"),
        ({"intensity": {"channel": "red"}}, r"lidar\.intensity\.field: required"),
        (
            {"intensity": {"field": "rgb", "channel": "red", "scale": 255}},
            r"lidar\.intensity: unknown key 'scale'",
        ),
        (
            {"intensity": {"field": "rgb", "channel": "red", "fill": 0.0}},
            r"lidar\.intensity: take the intensity from a colour channel .* not both",
        ),
        ({"reader": "ply"}, r"lidar\.intensity: only the pcd reader takes a colour channel"),
        (
            {"fields": {"x": "x", "y": "y", "z": "z", "intensity": "i"}},
            r"streams\.lidar: name an intensity source or an intensity block .* one of the two",
        ),
        ({"intensity": None}, r"streams\.lidar: name an intensity source or an intensity block"),
    ],
)
def test_an_intensity_channel_is_checked(
    tmp_path: Path, lidar: dict[str, object], message: str
) -> None:
    with pytest.raises(SpecError, match=message):
        load_manifest(_write(tmp_path, _lidar_payload(**lidar)))


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ({"param": "subset", "optional": True}, "optional and part need field"),
        (
            {"const": "a+b", "part": {"separator": "+", "index": 0, "count": 2}},
            "optional and part need field",
        ),
        (
            {"field": "a", "number": True, "part": {"separator": "+", "index": 0, "count": 2}},
            "part is for text; leave out number",
        ),
        (
            {"field": "a", "part": {"separator": "+", "index": 0, "count": 1}},
            r"part\.count: must be at least 2",
        ),
        (
            {"field": "a", "part": {"separator": "+", "index": 4, "count": 4}},
            r"part\.index: must be from 0 to 3",
        ),
        (
            {"field": "a", "part": {"separator": "+", "index": -1, "count": 4}},
            r"part\.index: must be from 0 to 3",
        ),
        ({"field": "a", "part": {"index": 0, "count": 2}}, r"part\.separator"),
        (
            {"field": "a", "part": {"separator": "+", "index": 0, "count": 2, "of": 1}},
            "unknown key 'of'",
        ),
    ],
)
def test_a_platform_part_is_checked(tmp_path: Path, value: dict[str, object], message: str) -> None:
    payload = _griffin()
    payload["scenes"]["index"]["platform"]["weather"] = value  # type: ignore[index]
    with pytest.raises(SpecError, match=r"scenes\.index\.platform\.weather.*" + message):
        load_manifest(_write(tmp_path, payload))


@pytest.mark.parametrize("extra", [{}, {"optional": True}])
def test_a_glob_platform_value_cannot_name_a_field(
    tmp_path: Path, extra: dict[str, object]
) -> None:
    payload = yaml.safe_load(builtin_manifest_path("opv2v").read_text(encoding="utf-8"))
    payload["scenes"]["glob"]["platform"]["weather"] = {"field": "info.weather", **extra}
    message = r"scenes\.glob\.platform\.weather\.field: scenes\.glob has no index row"
    with pytest.raises(SpecError, match=message):
        load_manifest(_write(tmp_path, payload))


def test_spec_version_and_adapter_name(tmp_path: Path) -> None:
    payload = _griffin()
    payload["spec_version"] = 2
    with pytest.raises(SpecError, match="spec_version"):
        load_manifest(_write(tmp_path, payload))
    payload = _griffin()
    payload["adapter"] = "Bad Name"
    with pytest.raises(SpecError, match="adapter"):
        load_manifest(_write(tmp_path, payload))


def test_agents_can_be_discovered(tmp_path: Path) -> None:
    payload = _griffin()
    payload["agents"] = {"discover": {"glob": "{scene}/{agent}/", "type": "vehicle"}}
    payload["scenes"] = {"glob": {"path": "{scene}/", "sample_source": "poses"}}
    payload["streams"]["poses"]["path"] = "{scene}/{agent}/{frame:06d}.yaml"  # type: ignore[index]
    payload["streams"]["sensors"]["path"] = "{scene}/{agent}/{sensor}.yaml"  # type: ignore[index]
    payload["streams"]["boxes"]["path"] = "{scene}/{agent}/{frame:06d}.txt"  # type: ignore[index]
    payload["streams"]["images"]["path"] = "{scene}/{agent}/{sensor}/{frame:06d}.png"  # type: ignore[index]
    payload["streams"]["lidar"]["path"] = "{scene}/{agent}/{frame:06d}.pcd"  # type: ignore[index]
    payload["streams"]["lidar"]["directory"] = "{scene}/{agent}"  # type: ignore[index]
    payload["streams"]["lidar"]["agents"] = None  # type: ignore[index]
    spec = load_manifest(_write(tmp_path, payload))
    assert spec.agents.discover is not None
    assert spec.agents.discover.exclude == ()
    assert spec.scenes.glob is not None
    assert spec.scenes.glob.sample_source == "poses"
