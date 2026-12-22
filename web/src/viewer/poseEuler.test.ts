// SPDX-License-Identifier: Apache-2.0
/**
 * Roll, pitch and yaw of a pose agree with `SE3.from_rpy_deg` (coperceive/se3.py).
 *
 * se3.py has no function from a rotation back to angles, so the parity is a
 * round trip: `tests/fixtures/pose_euler/rpy_round_trip.json` holds twenty
 * angle triples and the quaternions `from_rpy_deg` builds from them
 * (tests/test_pose_euler_fixture.py holds the file to se3.py), and here the
 * TypeScript function must give the angles back within 1e-6 rad.
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { DEG_PER_RAD, poseRpyRad, unwrapDeg, wrapDeg, type Rpy } from "./poseEuler.ts";
import type { Pose } from "./types.ts";

type FixtureRow = { rpy_deg: [number, number, number]; quat_wxyz: [number, number, number, number] };
const FIXTURE = JSON.parse(
  readFileSync(new URL("../../../tests/fixtures/pose_euler/rpy_round_trip.json", import.meta.url), "utf8"),
) as { poses: FixtureRow[] };

const RAD = Math.PI / 180;
const TOLERANCE_RAD = 1e-6;

function pose([qw, qx, qy, qz]: readonly number[]): Pose {
  return { qw: qw ?? 0, qx: qx ?? 0, qy: qy ?? 0, qz: qz ?? 0, tx: 0, ty: 0, tz: 0 };
}

function angles(value: Pose): Rpy {
  const found = poseRpyRad(value);
  assert.ok(found, "a rotation has angles");
  return found;
}

type Quat = [number, number, number, number];

function multiply(a: Quat, b: Quat): Quat {
  return [
    a[0] * b[0] - a[1] * b[1] - a[2] * b[2] - a[3] * b[3],
    a[0] * b[1] + a[1] * b[0] + a[2] * b[3] - a[3] * b[2],
    a[0] * b[2] - a[1] * b[3] + a[2] * b[0] + a[3] * b[1],
    a[0] * b[3] + a[1] * b[2] - a[2] * b[1] + a[3] * b[0],
  ];
}

/** Rz(yaw) · Ry(pitch) · Rx(roll) as a quaternion: this test's own forward build. */
function fromRpyDeg(roll: number, pitch: number, yaw: number): Quat {
  const half = (deg: number) => (deg * RAD) / 2;
  const qx: Quat = [Math.cos(half(roll)), Math.sin(half(roll)), 0, 0];
  const qy: Quat = [Math.cos(half(pitch)), 0, Math.sin(half(pitch)), 0];
  const qz: Quat = [Math.cos(half(yaw)), 0, 0, Math.sin(half(yaw))];
  return multiply(multiply(qz, qy), qx);
}

/** The rotation matrix of a quaternion, row by row. */
function matrix([w, x, y, z]: Quat): number[] {
  return [
    1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y),
    2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x),
    2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y),
  ];
}

function assertSameRotation(actual: Quat, expected: Quat, message: string): void {
  const a = matrix(actual);
  matrix(expected).forEach((value, item) => {
    assert.ok(Math.abs((a[item] ?? NaN) - value) < 1e-9, `${message}: matrix entry ${item}`);
  });
}

test("T1: twenty fixture poses give back the angles from_rpy_deg was given, within 1e-6 rad", () => {
  assert.equal(FIXTURE.poses.length, 20);
  for (const row of FIXTURE.poses) {
    const [roll, pitch, yaw] = row.rpy_deg;
    const found = angles(pose(row.quat_wxyz));
    const label = `rpy ${row.rpy_deg.join(", ")}`;
    assert.ok(Math.abs(found.roll - roll * RAD) <= TOLERANCE_RAD, `${label}: roll ${found.roll * DEG_PER_RAD}`);
    assert.ok(Math.abs(found.pitch - pitch * RAD) <= TOLERANCE_RAD, `${label}: pitch ${found.pitch * DEG_PER_RAD}`);
    assert.ok(Math.abs(found.yaw - yaw * RAD) <= TOLERANCE_RAD, `${label}: yaw ${found.yaw * DEG_PER_RAD}`);
  }
});

test("this test's forward build is the fixture's rotation, so the gimbal cases below use se3.py's convention", () => {
  for (const row of FIXTURE.poses) {
    assertSameRotation(fromRpyDeg(...row.rpy_deg), row.quat_wxyz, `rpy ${row.rpy_deg.join(", ")}`);
  }
});

test("T2: q and −q are one rotation and give identical angles", () => {
  const signs = new Set<number>();
  for (const row of FIXTURE.poses) {
    const [w, x, y, z] = row.quat_wxyz;
    signs.add(Math.sign(w));
    assert.deepEqual(angles(pose([-w, -x, -y, -z])), angles(pose(row.quat_wxyz)), `rpy ${row.rpy_deg.join(", ")}`);
  }
  assert.ok(signs.has(-1) && signs.has(1), "the fixture itself holds quaternions of both signs");
});

test("a quaternion that is not unit length gives the same angles; one without length gives none", () => {
  for (const row of FIXTURE.poses) {
    const scaled = angles(pose(row.quat_wxyz.map((value) => value * 3)));
    const unit = angles(pose(row.quat_wxyz));
    for (const key of ["roll", "pitch", "yaw"] as const) {
      assert.ok(Math.abs(scaled[key] - unit[key]) < 1e-12, key);
    }
  }
  assert.equal(poseRpyRad(pose([0, 0, 0, 0])), null);
  assert.equal(poseRpyRad(pose([Number.NaN, 0, 0, 1])), null);
});

test("the signs are the documented ones: nose down, left side up, counter-clockwise", () => {
  // Positive pitch tips body +x toward world −z.
  const pitched = fromRpyDeg(0, 20, 0);
  assert.ok((matrix(pitched)[6] ?? 0) < -0.3, "body x points down");
  assert.ok(Math.abs(angles(pose(pitched)).pitch - 20 * RAD) < 1e-12);
  // Positive roll lifts body +y (the left side).
  const rolled = fromRpyDeg(20, 0, 0);
  assert.ok((matrix(rolled)[7] ?? 0) > 0.3, "body y points up");
  assert.ok(Math.abs(angles(pose(rolled)).roll - 20 * RAD) < 1e-12);
  // Positive yaw turns body +x toward world +y; yaw 0 is world +x.
  const turned = fromRpyDeg(0, 0, 20);
  assert.ok((matrix(turned)[3] ?? 0) > 0.3, "body x points to +y");
  assert.ok(Math.abs(angles(pose(turned)).yaw - 20 * RAD) < 1e-12);
});

test("gimbal lock: roll is reported as 0, yaw carries the turn, and the rotation is unchanged", () => {
  for (const [roll, pitch, yaw, expectedYaw] of [
    [30, 90, 40, 10],
    [30, -90, 40, 70],
    [0, 90, -100, -100],
  ] as const) {
    const quat = fromRpyDeg(roll, pitch, yaw);
    const found = angles(pose(quat));
    assert.equal(found.roll, 0);
    assert.ok(Math.abs(found.pitch - pitch * RAD) < TOLERANCE_RAD, `pitch ${found.pitch * DEG_PER_RAD}`);
    assert.ok(Math.abs(found.yaw - expectedYaw * RAD) < TOLERANCE_RAD, `yaw ${found.yaw * DEG_PER_RAD}`);
    const again = fromRpyDeg(0, found.pitch * DEG_PER_RAD, found.yaw * DEG_PER_RAD);
    assertSameRotation(again, quat, `rpy ${roll}, ${pitch}, ${yaw}`);
  }
});

test("T2: a steady turn through ±180° with flipping quaternion signs has no spike after unwrapping", () => {
  const raw: number[] = [];
  for (let step = 0; step < 72; step += 1) {
    const quat = fromRpyDeg(2, -3, 170 + step * 10);
    const flipped = step % 2 === 1 ? (quat.map((value) => -value) as Quat) : quat;
    raw.push(angles(pose(flipped)).yaw * DEG_PER_RAD);
  }
  const rawSteps = raw.slice(1).map((value, item) => value - (raw[item] ?? 0));
  assert.ok(Math.min(...rawSteps) < -300, "the raw angle does wrap in this fixture");
  const unwrapped = unwrapDeg(raw) as number[];
  unwrapped.slice(1).forEach((value, item) => {
    assert.ok(Math.abs(value - (unwrapped[item] ?? 0) - 10) < 1e-9, `step ${item + 1} is the true 10°`);
  });
  assert.ok(Math.abs((unwrapped[0] ?? 0) - 170) < 1e-9, "the first value is not moved");
  assert.ok(Math.abs((unwrapped[71] ?? 0) - 880) < 1e-9, "two full turns later");
});

test("unwrapping carries across samples without a value, in both directions", () => {
  assert.deepEqual(unwrapDeg([170, null, -170, null, 175]), [170, null, 190, null, 175]);
  assert.deepEqual(unwrapDeg([-170, 170, null, -170]), [-170, -190, null, -170]);
  assert.deepEqual(unwrapDeg([null, 10, Number.NaN, 20]), [null, 10, null, 20]);
  assert.deepEqual(unwrapDeg([]), []);
});

test("unwrapping starts again where the caller says the turns are unknown, and only there", () => {
  const values = [170, -170, null, null, -170, 170, null, -170];
  // Carried throughout: every value stays within 180° of the one before it.
  assert.deepEqual(unwrapDeg(values), [170, 190, null, null, 190, 170, null, 190]);
  // Restarted at index 2 and 3: the value after them is left as it is, and unwrapping goes on from it.
  const restartAt = (index: number) => index === 2 || index === 3;
  assert.deepEqual(unwrapDeg(values, restartAt), [170, 190, null, null, -170, -190, null, -170]);
  assert.deepEqual(unwrapDeg(values, () => false), unwrapDeg(values));
});

test("wrapDeg gives the same angle in (−180°, 180°]", () => {
  assert.equal(wrapDeg(190), -170);
  assert.equal(wrapDeg(-190), 170);
  assert.equal(wrapDeg(540), 180);
  assert.equal(wrapDeg(-180), 180);
  assert.equal(wrapDeg(180), 180);
  assert.equal(wrapDeg(12.5), 12.5);
});
