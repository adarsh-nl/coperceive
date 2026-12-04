# SPDX-License-Identifier: Apache-2.0
"""Rotation encodings and axis remaps for adapter manifests.

Euler angles are always given as ``(about_x, about_y, about_z)``. ``order``
says how they compose: intrinsic ``abc`` is ``R = Ra @ Rb @ Rc`` (rotate about
``a``, then the new ``b``, then the new ``c``); extrinsic ``abc`` is
``R = Rc @ Rb @ Ra`` (fixed axes, ``a`` first). Intrinsic ``zyx`` is
:meth:`SE3.from_rpy_deg`.

An :class:`AxisRemap` takes a source axis convention (three letters from
F/B/L/R/U/D naming what source ``+x``, ``+y``, ``+z`` point at) onto the
library convention, which is ``FLU``: ``+x`` forward, ``+y`` left, ``+z`` up.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import cast

from coperceive.errors import CoperceiveError
from coperceive.se3 import SE3

Vec3 = tuple[float, float, float]
Rows3 = tuple[Vec3, Vec3, Vec3]

_UNIT: dict[str, Vec3] = {
    "F": (1.0, 0.0, 0.0),
    "B": (-1.0, 0.0, 0.0),
    "L": (0.0, 1.0, 0.0),
    "R": (0.0, -1.0, 0.0),
    "U": (0.0, 0.0, 1.0),
    "D": (0.0, 0.0, -1.0),
}


class RotationError(CoperceiveError):
    """A rotation encoding or an axis convention is malformed."""


def euler_to_se3(
    angles: tuple[float, float, float],
    *,
    order: str,
    intrinsic: bool,
    degrees: bool,
) -> SE3:
    if len(order) != 3 or set(order) != {"x", "y", "z"}:
        raise RotationError(f"euler order must be a permutation of xyz, got {order!r}")
    about = {"x": angles[0], "y": angles[1], "z": angles[2]}
    if not degrees:
        about = {axis: math.degrees(value) for axis, value in about.items()}
    sequence = order if intrinsic else order[::-1]
    if sequence == "zyx":
        # The closed form, so a reader that used from_rpy_deg before gets the
        # same bytes: composing three quaternions differs in the last ulp and
        # can land on the opposite sign of the same rotation.
        return SE3.from_rpy_deg(about["x"], about["y"], about["z"])
    result = SE3.identity()
    for axis in sequence:
        result = result.compose(_single(axis, about[axis]))
    return result


def _single(axis: str, degrees: float) -> SE3:
    if axis == "x":
        return SE3.from_rpy_deg(degrees, 0.0, 0.0)
    if axis == "y":
        return SE3.from_rpy_deg(0.0, degrees, 0.0)
    return SE3.from_rpy_deg(0.0, 0.0, degrees)


def quaternion_to_se3(values: Sequence[float], *, order: str) -> SE3:
    if len(values) != 4:
        raise RotationError(f"quaternion needs 4 values, got {len(values)}")
    if order == "wxyz":
        w, x, y, z = (float(v) for v in values)
    elif order == "xyzw":
        x, y, z, w = (float(v) for v in values)
    else:
        raise RotationError(f"quaternion order must be wxyz or xyzw, got {order!r}")
    norm = math.sqrt(w * w + x * x + y * y + z * z)
    if not math.isfinite(norm) or norm == 0.0:
        raise RotationError("quaternion has zero norm")
    return SE3(w / norm, x / norm, y / norm, z / norm, 0.0, 0.0, 0.0)


def matrix_to_se3(values: object, *, shape: str, column_major: bool = False) -> SE3:
    """Decode a nested or flat ``3x3``, ``3x4`` or ``4x4`` matrix."""
    try:
        rows, cols = (int(part) for part in shape.split("x"))
    except ValueError:
        raise RotationError(f"matrix shape must be 3x3, 3x4 or 4x4, got {shape!r}") from None
    if (rows, cols) not in {(3, 3), (3, 4), (4, 4)}:
        raise RotationError(f"matrix shape must be 3x3, 3x4 or 4x4, got {shape!r}")
    flat = _flatten(values)
    if len(flat) != rows * cols:
        raise RotationError(f"matrix {shape} needs {rows * cols} numbers, got {len(flat)}")
    grid = [[flat[r * cols + c] for c in range(cols)] for r in range(rows)]
    if column_major:
        grid = [[flat[c * rows + r] for c in range(cols)] for r in range(rows)]
    rotation: Rows3 = (
        (grid[0][0], grid[0][1], grid[0][2]),
        (grid[1][0], grid[1][1], grid[1][2]),
        (grid[2][0], grid[2][1], grid[2][2]),
    )
    translation: Vec3 = (0.0, 0.0, 0.0)
    if cols == 4:
        translation = (grid[0][3], grid[1][3], grid[2][3])
    if rows == 4 and [round(v, 12) for v in grid[3]] != [0.0, 0.0, 0.0, 1.0]:
        raise RotationError("matrix 4x4 last row must be 0 0 0 1")
    return SE3.from_matrix(rotation, translation)


# How far a pose matrix may stray from a rigid transform: each entry of R·Rᵀ − I, the
# determinant's distance from +1 and each entry of the last row's distance from 0 0 0 1.
# The V2V4Real test split's pose matrices are up to 1.5e-6 from rigid (|R·Rᵀ − I| and
# |det − 1|, all 294 records of one scenario, 2026-12-02); 1e-4 leaves a wide margin for
# that and still refuses a scale or shear of 0.01 %.
RIGID_TOLERANCE = 1e-4


def rigid_matrix_to_se3(values: object, *, column_major: bool = False) -> SE3:
    """Decode a nested 4×4 rigid transform: rotation upper-left 3×3, translation last column.

    Refused: anything that is not four rows of four numbers (a flat six-value
    ``[x, y, z, roll, yaw, pitch]`` list is named as such; nested values inside a row are
    refused), a last row other than
    ``0 0 0 1``, and a rotation block that is not orthonormal with determinant +1, each
    within :data:`RIGID_TOLERANCE`.
    """
    if isinstance(values, (list, tuple)):
        items = cast("list[object] | tuple[object, ...]", values)
        if len(items) == 6 and all(
            isinstance(v, (int, float)) and not isinstance(v, bool) for v in items
        ):
            raise RotationError(
                "is a flat list of 6 numbers, not a 4x4 matrix; a six-value "
                "[x, y, z, roll, yaw, pitch] pose is not read here"
            )
    shape_ok = isinstance(values, (list, tuple)) and len(values) == 4  # type: ignore[arg-type]
    if shape_ok:
        for row in cast("list[object]", values):
            if not isinstance(row, (list, tuple)) or len(row) != 4:  # type: ignore[arg-type]
                shape_ok = False
            elif any(isinstance(v, (list, tuple)) for v in cast("list[object]", row)):
                shape_ok = False
    if not shape_ok:
        raise RotationError("must be a 4x4 matrix: four rows of four numbers")
    flat = _flatten(cast(object, values))
    if len(flat) != 16:
        raise RotationError("must be a 4x4 matrix: four rows of four numbers")
    grid = [[flat[r * 4 + c] for c in range(4)] for r in range(4)]
    if column_major:
        grid = [[grid[c][r] for c in range(4)] for r in range(4)]
    if any(not math.isfinite(v) for v in flat):
        raise RotationError("matrix entries must be finite")
    last = max(abs(v - w) for v, w in zip(grid[3], (0.0, 0.0, 0.0, 1.0), strict=True))
    if last > RIGID_TOLERANCE:
        raise RotationError("matrix 4x4 last row must be 0 0 0 1")
    r: Rows3 = (
        (grid[0][0], grid[0][1], grid[0][2]),
        (grid[1][0], grid[1][1], grid[1][2]),
        (grid[2][0], grid[2][1], grid[2][2]),
    )
    off = max(
        abs(sum(r[i][k] * r[j][k] for k in range(3)) - (1.0 if i == j else 0.0))
        for i in range(3)
        for j in range(3)
    )
    if off > RIGID_TOLERANCE:
        raise RotationError(
            f"the rotation block is not orthonormal (largest |R·Rᵀ − I| entry {off:.3g}, "
            f"tolerance {RIGID_TOLERANCE:g})"
        )
    det = _det(r)
    if abs(det - 1.0) > RIGID_TOLERANCE:
        raise RotationError(
            f"the rotation block has determinant {det:.6g}, not +1 (tolerance {RIGID_TOLERANCE:g})"
        )
    pose = SE3.from_matrix(r, (grid[0][3], grid[1][3], grid[2][3]))
    # Six-digit entries leave the quaternion a few 1e-6 off unit length: normalise it.
    norm = math.sqrt(pose.qw**2 + pose.qx**2 + pose.qy**2 + pose.qz**2)
    return SE3(
        pose.qw / norm, pose.qx / norm, pose.qy / norm, pose.qz / norm, pose.tx, pose.ty, pose.tz
    )


def _flatten(values: object) -> list[float]:
    if isinstance(values, (list, tuple)):
        out: list[float] = []
        for item in cast("list[object] | tuple[object, ...]", values):
            out.extend(_flatten(item))
        return out
    if isinstance(values, bool) or not isinstance(values, (int, float)):
        raise RotationError("matrix entries must be numbers")
    return [float(values)]


@dataclass(frozen=True)
class AxisRemap:
    """``p_flu = M @ p_source``. ``M`` is a signed permutation with det +1."""

    rows: Rows3

    @staticmethod
    def parse(letters: str) -> AxisRemap:
        if len(letters) != 3 or any(ch not in _UNIT for ch in letters):
            raise RotationError(f"axes must be three letters from FBLRUD, got {letters!r}")
        columns = [_UNIT[ch] for ch in letters]
        used = {tuple(abs(v) for v in col) for col in columns}
        if len(used) != 3:
            raise RotationError(f"axes {letters!r} repeat an axis")
        rows: Rows3 = (
            (columns[0][0], columns[1][0], columns[2][0]),
            (columns[0][1], columns[1][1], columns[2][1]),
            (columns[0][2], columns[1][2], columns[2][2]),
        )
        if _det(rows) < 0:
            raise RotationError(f"axes {letters!r} are left-handed")
        return AxisRemap(rows)

    @staticmethod
    def parse_camera(letters: str) -> AxisRemap:
        """Source camera axes onto the library camera convention, ``RDF``."""
        return AxisRemap.parse("RDF").inverse().then(AxisRemap.parse(letters))

    def inverse(self) -> AxisRemap:
        r = self.rows
        return AxisRemap(
            ((r[0][0], r[1][0], r[2][0]), (r[0][1], r[1][1], r[2][1]), (r[0][2], r[1][2], r[2][2]))
        )

    def then(self, first: AxisRemap) -> AxisRemap:
        """``self @ first``: apply ``first``, then ``self``."""
        a, b = self.rows, first.rows
        rows = tuple(
            tuple(sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)) for i in range(3)
        )
        return AxisRemap(rows)  # type: ignore[arg-type]

    @property
    def is_identity(self) -> bool:
        return self.rows == ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))

    def point(self, p: Vec3) -> Vec3:
        return (
            self.rows[0][0] * p[0] + self.rows[0][1] * p[1] + self.rows[0][2] * p[2],
            self.rows[1][0] * p[0] + self.rows[1][1] * p[1] + self.rows[1][2] * p[2],
            self.rows[2][0] * p[0] + self.rows[2][1] * p[1] + self.rows[2][2] * p[2],
        )

    def as_se3(self) -> SE3:
        return SE3.from_matrix(self.rows)

    def inverse_se3(self) -> SE3:
        return self.inverse().as_se3()

    def world_from_body(self, world_from_source_body: SE3) -> SE3:
        """The same pose with the body axes expressed in FLU. The origin stays."""
        return world_from_source_body.compose(self.inverse_se3())

    def rotation(self, source_rotation: SE3) -> SE3:
        """Conjugate a rotation expressed in source axes: ``M R Mᵀ``."""
        return self.as_se3().compose(source_rotation).compose(self.inverse_se3())


@dataclass(frozen=True)
class Reflection:
    """One axis reflection for a left-handed source (ADR 0012).

    ``M = diag(1, -1, 1)`` for ``axis == "y"``. Points and translations map as
    ``p' = M p``; a rotation maps as the similarity ``R' = M R M``, which is again a
    proper rotation (in Euler terms yaw and roll change sign, pitch keeps it). The
    reflection is applied before the ``AxisRemap`` of the body or camera, so those
    letters describe the axes after it.
    """

    axis: str

    @staticmethod
    def parse(axis: str) -> Reflection:
        if axis != "y":
            raise RotationError(f"reflect_axis must be y, got {axis!r}")
        return Reflection(axis)

    @property
    def signs(self) -> Vec3:
        return (1.0, -1.0, 1.0)

    def point(self, p: Vec3) -> Vec3:
        s = self.signs
        return (s[0] * p[0], s[1] * p[1], s[2] * p[2])

    def se3(self, transform: SE3) -> SE3:
        """``M ∘ T ∘ M``: the same rigid motion seen in the reflected coordinates."""
        rotation = transform.translation(0.0, 0.0, 0.0)
        basis = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
        columns = [rotation.apply(axis) for axis in basis]
        s = self.signs
        rows: Rows3 = (
            (s[0] * s[0] * columns[0][0], s[0] * s[1] * columns[1][0], s[0] * s[2] * columns[2][0]),
            (s[1] * s[0] * columns[0][1], s[1] * s[1] * columns[1][1], s[1] * s[2] * columns[2][1]),
            (s[2] * s[0] * columns[0][2], s[2] * s[1] * columns[1][2], s[2] * s[2] * columns[2][2]),
        )
        return SE3.from_matrix(rows, self.point((transform.tx, transform.ty, transform.tz)))


def remap_transform(parent: AxisRemap, child: AxisRemap, parent_from_child: SE3) -> SE3:
    """Re-express ``parent ← child`` when both frames change axes."""
    return parent.as_se3().compose(parent_from_child).compose(child.inverse_se3())


def _det(r: Rows3) -> float:
    return (
        r[0][0] * (r[1][1] * r[2][2] - r[1][2] * r[2][1])
        - r[0][1] * (r[1][0] * r[2][2] - r[1][2] * r[2][0])
        + r[0][2] * (r[1][0] * r[2][1] - r[1][1] * r[2][0])
    )
