# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import math

import pytest
from coperceive.adapters.rotation import (
    AxisRemap,
    RotationError,
    euler_to_se3,
    matrix_to_se3,
    quaternion_to_se3,
)
from coperceive.se3 import SE3


def test_zyx_intrinsic_degrees_is_from_rpy_deg() -> None:
    got = euler_to_se3((10.0, -20.0, 35.0), order="zyx", intrinsic=True, degrees=True)
    assert got.almost_equal(SE3.from_rpy_deg(10.0, -20.0, 35.0))


def test_radians_are_converted() -> None:
    got = euler_to_se3((0.0, 0.0, math.pi / 2), order="zyx", intrinsic=True, degrees=False)
    assert got.almost_equal(SE3.from_rpy_deg(0.0, 0.0, 90.0))


def test_extrinsic_xyz_equals_intrinsic_zyx() -> None:
    # Extrinsic xyz (fixed axes, x first) is the same product as intrinsic zyx.
    a = euler_to_se3((10.0, 20.0, 30.0), order="xyz", intrinsic=False, degrees=True)
    b = euler_to_se3((10.0, 20.0, 30.0), order="zyx", intrinsic=True, degrees=True)
    assert a.almost_equal(b)


def test_unknown_order_is_an_error() -> None:
    with pytest.raises(RotationError, match="order"):
        euler_to_se3((0.0, 0.0, 0.0), order="zzz", intrinsic=True, degrees=True)


def test_quaternion_field_order_and_normalisation() -> None:
    yaw90 = SE3.from_rpy_deg(0.0, 0.0, 90.0)
    wxyz = (yaw90.qw, yaw90.qx, yaw90.qy, yaw90.qz)
    assert quaternion_to_se3(wxyz, order="wxyz").almost_equal(yaw90)
    xyzw = (yaw90.qx, yaw90.qy, yaw90.qz, yaw90.qw)
    assert quaternion_to_se3(xyzw, order="xyzw").almost_equal(yaw90)
    scaled = tuple(2.0 * v for v in wxyz)
    assert quaternion_to_se3(scaled, order="wxyz").almost_equal(yaw90)
    with pytest.raises(RotationError, match="zero"):
        quaternion_to_se3((0.0, 0.0, 0.0, 0.0), order="wxyz")


def test_matrix_4x4_row_major_gives_rotation_and_translation() -> None:
    rows = [[0.0, -1.0, 0.0, 1.0], [1.0, 0.0, 0.0, 2.0], [0.0, 0.0, 1.0, 3.0], [0.0, 0.0, 0.0, 1.0]]
    got = matrix_to_se3(rows, shape="4x4")
    assert got.almost_equal(SE3.from_rpy_deg(0.0, 0.0, 90.0).translation(1.0, 2.0, 3.0))
    flat = [v for row in rows for v in row]
    assert matrix_to_se3(flat, shape="4x4").almost_equal(got)
    with pytest.raises(RotationError, match="16"):
        matrix_to_se3(flat[:-1], shape="4x4")


def test_matrix_3x4_and_3x3() -> None:
    rows = [[1.0, 0.0, 0.0, 0.5], [0.0, 1.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0]]
    assert matrix_to_se3(rows, shape="3x4").almost_equal(SE3.identity().translation(0.5, 0, 0))
    assert matrix_to_se3([[1, 0, 0], [0, 1, 0], [0, 0, 1]], shape="3x3").almost_equal(
        SE3.identity()
    )


def test_axis_remap_flu_is_identity_and_rdf_to_flu_sends_forward_to_x() -> None:
    assert AxisRemap.parse("FLU").is_identity
    remap = AxisRemap.parse("RDF")  # OpenCV camera: x right, y down, z forward
    # A point 1 m ahead of an RDF camera is (0, 0, 1). In FLU it is (1, 0, 0).
    assert remap.point((0.0, 0.0, 1.0)) == pytest.approx((1.0, 0.0, 0.0))
    # Right in RDF is +x. In FLU, right is -y.
    assert remap.point((1.0, 0.0, 0.0)) == pytest.approx((0.0, -1.0, 0.0))
    with pytest.raises(RotationError, match="axes"):
        AxisRemap.parse("FFU")
    with pytest.raises(RotationError, match="axes"):
        AxisRemap.parse("FLB")


def test_axis_remap_conjugates_a_pose() -> None:
    # A body in RFU (x right, y forward, z up) with yaw 90° about z. After the
    # remap into FLU the same physical rotation is still yaw 90° about z.
    remap = AxisRemap.parse("RFU")
    pose = SE3.from_rpy_deg(0.0, 0.0, 90.0).translation(1.0, 2.0, 3.0)
    world_from_body_flu = remap.world_from_body(pose)
    # World stays the source world; only the body axes changed. The origin
    # does not move.
    assert (world_from_body_flu.tx, world_from_body_flu.ty, world_from_body_flu.tz) == (
        1.0,
        2.0,
        3.0,
    )
    # Body FLU forward (1,0,0) is source body (0,1,0); the source pose takes
    # (0,1,0) to (-1, 0, 0) + t.
    ahead = world_from_body_flu.apply((1.0, 0.0, 0.0))
    assert ahead == pytest.approx((0.0, 2.0, 3.0))


def test_camera_remap_targets_rdf_not_flu() -> None:
    assert AxisRemap.parse_camera("RDF").is_identity
    # An OpenGL-style camera (x right, y up, z back) looks along -z. In RDF
    # that direction is +z, and its up (+y) is RDF -y.
    rub = AxisRemap.parse_camera("RUB")
    assert rub.point((0.0, 0.0, -1.0)) == pytest.approx((0.0, 0.0, 1.0))
    assert rub.point((0.0, 1.0, 0.0)) == pytest.approx((0.0, -1.0, 0.0))
    assert AxisRemap.parse("RFU").inverse().then(AxisRemap.parse("RFU")).is_identity


def test_intrinsic_zyx_is_bit_identical_to_from_rpy_deg() -> None:
    # The Griffin regression needs the same bytes, not just the same rotation:
    # the old reader calls from_rpy_deg directly, so this path must too.
    for angles in ((10.0, -20.0, 35.0), (0.3, 179.0, -91.5), (-45.0, 0.0, 0.0), (0.0, 0.0, 123.4)):
        got = euler_to_se3(angles, order="zyx", intrinsic=True, degrees=True)
        want = SE3.from_rpy_deg(*angles)
        assert (got.qw, got.qx, got.qy, got.qz) == (want.qw, want.qx, want.qy, want.qz)


def test_reflection_mirrors_yaw_and_roll_keeps_pitch() -> None:
    from coperceive.adapters.rotation import Reflection

    reflected = Reflection.parse("y").se3(SE3.from_rpy_deg(10.0, 20.0, 30.0).translation(1, 2, 3))
    assert reflected.almost_equal(SE3.from_rpy_deg(-10.0, 20.0, -30.0).translation(1, -2, 3))


def test_reflection_is_an_involution_and_refuses_other_axes() -> None:
    from coperceive.adapters.rotation import Reflection

    pose = SE3.from_rpy_deg(-7.0, 3.0, 125.0).translation(4.0, -5.0, 6.0)
    twice = Reflection.parse("y").se3(Reflection.parse("y").se3(pose))
    assert twice.almost_equal(pose)
    with pytest.raises(RotationError, match="reflect_axis"):
        Reflection.parse("x")


def _rotation_rows(pose: SE3) -> list[list[float]]:
    rotation = pose.translation(0.0, 0.0, 0.0)
    columns = [rotation.apply(axis) for axis in ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))]
    return [[columns[j][i] for j in range(3)] for i in range(3)]


def _det3(r: list[list[float]]) -> float:
    return (
        r[0][0] * (r[1][1] * r[2][2] - r[1][2] * r[2][1])
        - r[0][1] * (r[1][0] * r[2][2] - r[1][2] * r[2][0])
        + r[0][2] * (r[1][0] * r[2][1] - r[1][1] * r[2][0])
    )


def test_reflected_rigid_4x4_stays_proper_and_keeps_the_pitch_of_body_x() -> None:
    from coperceive.adapters.rotation import Reflection, rigid_matrix_to_se3

    # Synthetic pose: yaw 33°, nose 30° down, roll 7°, as a row-major 4x4.
    r = _rotation_rows(SE3.from_rpy_deg(7.0, 30.0, 33.0))
    matrix = [[*r[0], 12.5], [*r[1], -40.25], [*r[2], 1.75], [0.0, 0.0, 0.0, 1.0]]
    reflected = Reflection.parse("y").se3(rigid_matrix_to_se3(matrix))
    got = _rotation_rows(reflected)
    assert _det3(got) == pytest.approx(1.0, abs=1e-12)
    # Body +x is mirrored in y; its world-z (the pitch) is the source R[2][0].
    assert [got[0][0], got[1][0], got[2][0]] == pytest.approx([r[0][0], -r[1][0], r[2][0]])
    assert got[2][0] == pytest.approx(-math.sin(math.radians(30.0)))
    assert (reflected.tx, reflected.ty, reflected.tz) == pytest.approx((12.5, 40.25, 1.75))


def test_rigid_4x4_refuses_a_reflection_matrix() -> None:
    from coperceive.adapters.rotation import rigid_matrix_to_se3

    mirror = [[1.0, 0.0, 0.0, 0.0], [0.0, -1.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0], [0, 0, 0, 1]]
    with pytest.raises(RotationError, match="determinant"):
        rigid_matrix_to_se3(mirror)
